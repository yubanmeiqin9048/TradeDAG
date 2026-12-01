"""
外部人工成交的确定性分摊；只接受调用方已排除本地未知原单的成交。
"""

import json
from collections import Counter
from datetime import timedelta
from decimal import Decimal
from sqlite3 import Connection
from uuid import uuid4

from pydantic import TypeAdapter

from app.terminal_api.models import FillEvidence
from contracts.common import PositionKey, Problem, Rejected, Security
from contracts.ledger import AccountSnapshot, ExternalAllocation, ExternalTrade, FeeRule

from .book import BEIJING, ZERO
from .settlement import CENT, Settlement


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

    def external_trades(self, tx: Connection) -> tuple[ExternalTrade, ...]:
        """
        只读已入账记录，页面不重新采集或重新分配人工成交。
        """
        result = []
        for identity, evidence, allocation in tx.execute(
            "SELECT id,evidence,allocation FROM wb_external_fill ORDER BY rowid DESC"
        ):
            fill = TypeAdapter(FillEvidence).validate_json(evidence)
            if fill.side is None or fill.occurred_at is None or fill.security.exchange.value not in ("SH", "SZ"):
                raise Rejected(Problem("format_mismatch", "已入账人工成交缺少必要身份"))
            result.append(
                ExternalTrade(
                    identity,
                    fill.reference.order_date,
                    fill.reference.contract_number,
                    fill.fill_date,
                    fill.fill_id,
                    Security(fill.security.exchange.value, fill.security.code),
                    fill.side.value,
                    fill.occurred_at,
                    TypeAdapter(tuple[ExternalAllocation, ...]).validate_json(allocation),
                )
            )
        return tuple(result)

    def establish_external_fees(self, tx: Connection, fills: tuple[FillEvidence, ...]) -> None:
        """
        基准前成交只固定同委托累计计费依据，不重复调整现金或份额。
        """
        if not fills:
            return
        stored = tx.execute("SELECT rule FROM wb_fee_rule WHERE id=1").fetchone()
        if stored is None:
            raise Rejected(Problem("missing_input", "基准成交需要账户费用规则"))
        amounts: dict[str, Decimal] = {}
        for fill in fills:
            if not fill.amount.is_finite() or fill.amount <= 0 or fill.side is None:
                raise Rejected(Problem("insufficient_evidence", "基准成交金额或方向无效"))
            key = TypeAdapter(type(fill.reference)).dump_json(fill.reference).decode()
            amounts[key] = amounts.get(key, ZERO) + fill.amount
        tx.executemany(
            "INSERT INTO wb_external_order VALUES(?,?,?)",
            ((key, str(amount), stored[0]) for key, amount in amounts.items()),
        )

    def establish_external_baseline(self, tx: Connection, account: AccountSnapshot) -> None:
        """
        核清既有归属后建立未分配资产基准；已有基准不能被余额覆盖。
        """
        if tx.execute("SELECT 1 FROM wb_external_cash").fetchone():
            return
        if account.available_cash is None or account.frozen_cash is None:
            raise Rejected(Problem("read_failed", "建立基准需要有效现金证据"))
        owned_cash = sum((Decimal(row[0]) for row in tx.execute("SELECT cash FROM wb_unit")), ZERO)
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
        tx.execute("INSERT INTO wb_external_cash VALUES(1,?)", (str(cash),))
        for holding in account.holdings:
            quantity = holding.shares - owned[holding.security]
            mature_total = holding.sellable_shares + holding.frozen_sell_shares
            if mature_total > holding.shares or mature_total < mature[holding.security]:
                raise Rejected(Problem("blocked", "基准可卖、冻结与既有批次不符，请先核对"))
            sellable = min(quantity, mature_total - mature[holding.security])
            for shares, bought in ((sellable, today - timedelta(days=1)), (quantity - sellable, today)):
                if shares:
                    tx.execute(
                        "INSERT INTO wb_external_lot VALUES(?,?,?,?,?)",
                        (uuid4().hex, holding.security.market, holding.security.code, bought.isoformat(), shares),
                    )

    def apply_external_fill(self, tx: Connection, fill: FillEvidence) -> tuple[ExternalAllocation, ...]:
        """
        成交去重后按未预占资源分摊；缺资源或日期证据抛错，由调用方回滚并阻断新委托。
        """
        identity = external_identity(fill)
        adapter = TypeAdapter(FillEvidence)
        allocation_adapter = TypeAdapter(tuple[ExternalAllocation, ...])
        prior = tx.execute("SELECT evidence,allocation FROM wb_external_fill WHERE id=?", (identity,)).fetchone()
        if prior:
            if adapter.validate_json(prior[0]) != fill:
                raise Rejected(Problem("insufficient_evidence", "同一人工成交出现矛盾事实"))
            return allocation_adapter.validate_json(prior[1])
        if (
            fill.side is None
            or fill.quantity <= 0
            or not fill.amount.is_finite()
            or fill.amount <= 0
            or fill.amount % CENT
            or not fill.fill_id
            or not fill.reference.contract_number
            or fill.occurred_at is None
            or fill.occurred_at.utcoffset() is None
            or fill.occurred_at.astimezone(BEIJING).date() != fill.fill_date
            or fill.reference.order_date > fill.fill_date
            or fill.occurred_at > self.clock.now()
        ):
            raise Rejected(Problem("insufficient_evidence", "人工成交缺少可靠的原始身份、日期、金额或时间"))
        row = tx.execute("SELECT cash FROM wb_external_cash WHERE id=1").fetchone()
        if row is None:
            raise Rejected(Problem("blocked", "尚未建立账户成交基准"))
        unassigned = Decimal(row[0])
        order_key = TypeAdapter(type(fill.reference)).dump_json(fill.reference).decode()
        previous = tx.execute("SELECT amount,rule FROM wb_external_order WHERE id=?", (order_key,)).fetchone()
        if previous:
            amount, rule = Decimal(previous[0]), TypeAdapter(FeeRule).validate_json(previous[1])
        else:
            stored = tx.execute("SELECT rule FROM wb_fee_rule WHERE id=1").fetchone()
            if stored is None:
                raise Rejected(Problem("missing_input", "人工成交归属需要账户费用规则"))
            amount, rule = ZERO, TypeAdapter(FeeRule).validate_json(stored[0])
        side = fill.side.value
        fee = self.cumulative_fee(rule, side, amount + fill.amount) - self.cumulative_fee(rule, side, amount)
        market = fill.security.exchange.value
        if market not in ("SH", "SZ"):
            raise Rejected(Problem("unsupported", "人工成交市场不受支持"))
        security = Security(market, fill.security.code)
        units = {uid: Decimal(cash) for uid, cash in tx.execute("SELECT id,cash FROM wb_unit ORDER BY rowid")}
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
            tx.execute(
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
            lots = tx.execute(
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
                tx.execute("UPDATE wb_external_lot SET shares=shares-? WHERE id=?", (take, lid))
                remaining -= take
            for uid, q in quantities.items():
                if uid and q:
                    self._consume_lots(tx, PositionKey(uid, security), q, fill.fill_date)
        for allocation in allocations:
            if allocation.unit_id:
                tx.execute(
                    "UPDATE wb_unit SET cash=? WHERE id=?",
                    (str(units[allocation.unit_id] + allocation.cash_delta), allocation.unit_id),
                )
            else:
                tx.execute("UPDATE wb_external_cash SET cash=? WHERE id=1", (str(unassigned + allocation.cash_delta),))
        tx.execute(
            "INSERT INTO wb_external_order VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET amount=excluded.amount",
            (order_key, str(amount + fill.amount), TypeAdapter(FeeRule).dump_json(rule).decode()),
        )
        tx.execute(
            "INSERT INTO wb_external_fill VALUES(?,?,?)",
            (identity, adapter.dump_json(fill).decode(), allocation_adapter.dump_json(allocations).decode()),
        )
        tx.execute("UPDATE wb_account_revision SET value=value+1 WHERE id=1")
        return allocations
