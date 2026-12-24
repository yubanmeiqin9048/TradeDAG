"""
交易单元、资产归属、持仓批次、费用规则、记账记录、预占、外部人工成交与现金同步的集中存储定义及类型化访问接口。
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from sqlite3 import Connection
from typing import Literal, cast

from pydantic import TypeAdapter

from contracts.common import BEIJING, ChangeTopic, PositionKey, Security, Side
from contracts.execution import Fill, Plan
from contracts.ledger import (
    AccountHolding,
    CashAdjustment,
    CashSync,
    DifferenceCode,
    ExternalAllocation,
    ExternalFill,
    ExternalOrderRef,
    ExternalTrade,
    FeeRule,
    Lot,
    Reservation,
    RiskConstraintValidity,
    SimulationCycle,
    SimulationTrade,
    TradingEnvironment,
    TradingMode,
    UnitBlocker,
    UnitConfig,
    UnitManualRiskOverride,
    UnitRiskConstraint,
    difference_blocker,
)
from contracts.runtime import ReadTx, WriteTx
from contracts.workbench import Allocation, AllocationView

from ._codec import canonical_json
from .change_tracking import ChangeRule, change_revisions
from .schema import ResourceTrigger, SchemaComponent
from .tx import _read_conn, _write_conn

_ZERO = Decimal(0)
_DIFFERENCE_EMPTY_MARKET = ""
_DIFFERENCE_EMPTY_CODE = ""
_RESOURCE_TRIGGER_LIVE_POSTING = "(SELECT cycle_id FROM wb_reservation WHERE order_id=NEW.order_id) IS NULL"
_RESOURCE_TRIGGER_LIVE_RESERVATION_STATUS = "NEW.cycle_id IS NULL AND NEW.status != OLD.status"
_RESOURCE_TRIGGER_ALLOCATION_STATUS = "NEW.status != OLD.status"
_UNIT_CONFIG = TypeAdapter(UnitConfig)
_FEE_RULE = TypeAdapter(FeeRule)
_FILL = TypeAdapter(Fill)
_PLAN = TypeAdapter(Plan)
_CASH_SYNC = TypeAdapter(CashSync)
_EXTERNAL_FILL = TypeAdapter(ExternalFill)
_EXTERNAL_ORDER_REF = TypeAdapter(ExternalOrderRef)
_EXTERNAL_ALLOCATIONS = TypeAdapter(tuple[ExternalAllocation, ...])


def _external_order_key(reference: ExternalOrderRef) -> str:
    return _EXTERNAL_ORDER_REF.dump_json(reference).decode()


def _difference_security(market: str, code: str, name: str | None) -> Security | None:
    return Security(cast(Literal["SH", "SZ"], market), code, name) if market else None


def _difference_row(unit_id: str, blocker: UnitBlocker) -> tuple[str, str, str, str, str | None]:
    security = blocker.security
    return (
        unit_id,
        blocker.code,
        security.market if security else _DIFFERENCE_EMPTY_MARKET,
        security.code if security else _DIFFERENCE_EMPTY_CODE,
        security.name if security else None,
    )


def _allocation_values(view: AllocationView) -> tuple[str, str, str, str]:
    return (
        view.allocation_id,
        view.allocation.model_dump_json(),
        view.snapshot_received_at.isoformat(),
        view.status,
    )


def _allocation_view(allocation_id: str, body: str, snapshot_received_at: str, status: str) -> AllocationView:
    return AllocationView(
        allocation_id=allocation_id,
        allocation=Allocation.model_validate_json(body),
        snapshot_received_at=datetime.fromisoformat(snapshot_received_at),
        status=cast(Literal["preview", "confirmed"], status),
    )


@dataclass(frozen=True)
class UnitRecord:
    """
    已持久化的交易单元基础记录；不含汇总预占、名额或差异等派生视图字段。
    """

    unit_id: str
    config: UnitConfig
    archived: bool
    cash: Decimal
    environment: TradingEnvironment = "live"
    fee_rule: FeeRule | None = None
    cycle_id: str | None = None


@dataclass(frozen=True)
class ExternalLotRecord:
    """
    未分配持仓批次记录；用于建基准、人工买入建批及按买入日期与入账次序供归属或人工卖出消耗。
    """

    lot_id: str
    security: Security
    bought: date
    shares: int


@dataclass(frozen=True)
class ExternalLotDeduction:
    """
    扣减单条未分配持仓批次的股数输入。
    """

    lot_id: str
    deduct_shares: int


@dataclass(frozen=True)
class LotConsumption:
    """
    FIFO 卖出后单条单元批次的剩余股数与剩余含费成本更新项。
    """

    lot_id: str
    remaining_shares: int
    remaining_amount: Decimal
    remaining_fee: Decimal


@dataclass(frozen=True)
class ExternalOrderFeeState:
    """
    同一外部委托累计成交金额及固定费用规则。
    """

    cumulative_amount: Decimal
    fee_rule: FeeRule


@dataclass(frozen=True)
class ActiveCycleBaseline:
    """
    虚拟交易单元当前活动模拟周期的本金基准（起始时刻、初始资金与净追加调整，元）。
    """

    unit_id: str
    cycle_id: str
    started_at: datetime
    initial_cash: Decimal
    net_adjustment: Decimal


@dataclass(frozen=True)
class LedgerPosting:
    """
    已入账成交的账本原始记账记录；按入账次序供总览交易分析重放 FIFO 成本与归因收益。
    """

    fill_id: str
    order_id: str
    plan_id: str
    unit_id: str
    cycle_id: str | None
    environment: TradingEnvironment
    security: Security
    side: Side
    trading_date: date
    shares: int
    amount: Decimal
    fee: Decimal
    cost_removed: Decimal
    batch_id: str = ""
    main_node_id: str = ""
    limit_price: Decimal = _ZERO
    confirmation: Literal["manual", "auto"] = "manual"
    commission_rate: Decimal = _ZERO
    minimum_commission: Decimal = _ZERO
    occurred_at: datetime | None = None
    broker_fill_id: str = ""


def install_portfolio_tables(conn: Connection) -> None:
    """
    在初始化事务内创建账本持久化表；金额均按十进制文本保存。

    :param conn: 初始化事务内的底层 SQLite 连接。
    """
    for ddl in (
        """CREATE TABLE wb_unit (
            id TEXT PRIMARY KEY, config TEXT NOT NULL, archived INTEGER NOT NULL, cash TEXT NOT NULL,
            environment TEXT NOT NULL CHECK(environment IN ('live','simulated')), fee_rule TEXT,
            CHECK((environment='simulated') = (fee_rule IS NOT NULL)))""",
        """CREATE TABLE wb_cycle (
            id TEXT PRIMARY KEY, unit_id TEXT NOT NULL REFERENCES wb_unit(id), started TEXT NOT NULL,
            initial_cash TEXT NOT NULL, ended TEXT, closing_cash TEXT)""",
        "CREATE UNIQUE INDEX wb_current_cycle ON wb_cycle(unit_id) WHERE ended IS NULL",
        """CREATE TABLE wb_adjustment (
            cycle_id TEXT NOT NULL REFERENCES wb_cycle(id), adjusted TEXT NOT NULL, amount TEXT NOT NULL,
            balance TEXT NOT NULL)""",
        """CREATE TABLE wb_lot (
            id TEXT PRIMARY KEY, unit_id TEXT NOT NULL REFERENCES wb_unit(id), market TEXT, code TEXT, name TEXT,
            bought TEXT, shares INTEGER, amount TEXT, fee TEXT, fill_id TEXT UNIQUE)""",
        """CREATE TABLE wb_reservation (
            id TEXT PRIMARY KEY, order_id TEXT NOT NULL UNIQUE, plan_id TEXT NOT NULL UNIQUE, plan TEXT NOT NULL,
            unit_id TEXT NOT NULL REFERENCES wb_unit(id), market TEXT, code TEXT, name TEXT, cash TEXT, shares INTEGER,
            status TEXT NOT NULL, cycle_id TEXT REFERENCES wb_cycle(id))""",
        """CREATE TABLE wb_posting (
            fill_id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES wb_reservation(order_id),
            evidence TEXT NOT NULL, fee TEXT NOT NULL, cost_removed TEXT NOT NULL)""",
        "CREATE TABLE wb_fee_rule (id INTEGER PRIMARY KEY CHECK(id=1), rule TEXT NOT NULL)",
        """CREATE TABLE wb_difference (
            unit_id TEXT NOT NULL REFERENCES wb_unit(id), reason_code TEXT NOT NULL, market TEXT NOT NULL,
            security_code TEXT NOT NULL, name TEXT, PRIMARY KEY(unit_id,reason_code,market,security_code))""",
        """CREATE TABLE wb_allocation (
            id TEXT PRIMARY KEY, body TEXT NOT NULL, snapshot_received_at TEXT NOT NULL,
            status TEXT NOT NULL, confirmed_snapshot TEXT)""",
        "CREATE TABLE wb_external_cash(id INTEGER PRIMARY KEY CHECK(id=1), cash TEXT NOT NULL)",
        "CREATE TABLE wb_external_lot(id TEXT PRIMARY KEY, market TEXT, code TEXT, name TEXT, bought TEXT, shares INTEGER NOT NULL)",
        "CREATE TABLE wb_external_fill(id TEXT PRIMARY KEY, evidence TEXT NOT NULL, allocation TEXT NOT NULL)",
        "CREATE TABLE wb_external_order(id TEXT PRIMARY KEY, amount TEXT NOT NULL, rule TEXT NOT NULL)",
        "CREATE TABLE wb_cash_sync(id INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL)",
        """CREATE TABLE wb_day_start_position (
            unit_id TEXT NOT NULL REFERENCES wb_unit(id),
            cycle_id TEXT NOT NULL,
            trading_date TEXT NOT NULL,
            market TEXT NOT NULL,
            code TEXT NOT NULL,
            shares INTEGER NOT NULL,
            PRIMARY KEY(unit_id, cycle_id, trading_date, market, code)
        )""",
        """CREATE TABLE wb_unit_risk_override (
            unit_id TEXT PRIMARY KEY REFERENCES wb_unit(id),
            trading_mode TEXT CHECK(trading_mode IS NULL OR trading_mode IN ('allow_all','reduce_only','paused')),
            total_position_pct TEXT,
            trading_date TEXT NOT NULL,
            locked_today INTEGER NOT NULL CHECK(locked_today IN (0,1)),
            updated_at TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            until_cleared INTEGER NOT NULL CHECK(until_cleared IN (0,1))
        )""",
        """CREATE TABLE wb_unit_risk_constraint (
            unit_id TEXT NOT NULL REFERENCES wb_unit(id),
            workflow_id TEXT NOT NULL,
            entry_id TEXT NOT NULL,
            trading_mode TEXT NOT NULL CHECK(trading_mode IN ('allow_all','reduce_only','paused')),
            total_position_pct TEXT,
            validity TEXT NOT NULL CHECK(validity IN ('trading_day','permanent')),
            trading_date TEXT NOT NULL,
            run_id TEXT,
            updated_at TEXT NOT NULL,
            label TEXT NOT NULL DEFAULT '',
            permanent_mode TEXT,
            permanent_cap TEXT,
            permanent_label TEXT NOT NULL DEFAULT '',
            PRIMARY KEY(unit_id, workflow_id, entry_id)
        )""",
    ):
        conn.execute(ddl)


PORTFOLIO_SCHEMA = SchemaComponent(
    name="portfolio",
    tables=(
        "wb_unit",
        "wb_cycle",
        "wb_adjustment",
        "wb_lot",
        "wb_reservation",
        "wb_posting",
        "wb_fee_rule",
        "wb_difference",
        "wb_allocation",
        "wb_external_cash",
        "wb_external_lot",
        "wb_external_fill",
        "wb_external_order",
        "wb_cash_sync",
        "wb_day_start_position",
        "wb_unit_risk_override",
        "wb_unit_risk_constraint",
    ),
    indexes=("wb_current_cycle",),
    install=install_portfolio_tables,
    resource_triggers=(
        ResourceTrigger("wb_posting", "INSERT", _RESOURCE_TRIGGER_LIVE_POSTING),
        ResourceTrigger("wb_reservation", "UPDATE", _RESOURCE_TRIGGER_LIVE_RESERVATION_STATUS),
        ResourceTrigger("wb_allocation", "UPDATE", _RESOURCE_TRIGGER_ALLOCATION_STATUS),
    ),
    change_rules=(
        ChangeRule("wb_cycle", ("unit_id", "started", "initial_cash", "ended", "closing_cash"), ("account",)),
        ChangeRule("wb_adjustment", ("cycle_id", "adjusted", "amount", "balance"), ("account",)),
        ChangeRule("wb_unit", ("config", "archived", "cash", "environment", "fee_rule"), ("account",)),
        ChangeRule(
            "wb_lot",
            ("unit_id", "market", "code", "name", "bought", "shares", "amount", "fee", "fill_id"),
            ("account",),
        ),
        ChangeRule(
            "wb_reservation",
            (
                "order_id",
                "plan_id",
                "plan",
                "unit_id",
                "market",
                "code",
                "name",
                "cash",
                "shares",
                "status",
                "cycle_id",
            ),
            ("account",),
        ),
        ChangeRule("wb_posting", ("order_id", "evidence", "fee", "cost_removed"), ("account",)),
        ChangeRule("wb_fee_rule", ("rule",), ("account",)),
        ChangeRule("wb_difference", ("unit_id", "reason_code", "market", "security_code", "name"), ("account",)),
        ChangeRule("wb_allocation", ("body", "snapshot_received_at", "status", "confirmed_snapshot"), ("account",)),
        ChangeRule("wb_external_cash", ("cash",), ("account",)),
        ChangeRule("wb_external_lot", ("market", "code", "name", "bought", "shares"), ("account",)),
        ChangeRule("wb_external_fill", ("evidence", "allocation"), ("account",)),
        ChangeRule("wb_external_order", ("amount", "rule"), ("account",)),
        ChangeRule("wb_cash_sync", ("body",), ("account",)),
        ChangeRule(
            "wb_day_start_position", ("unit_id", "cycle_id", "trading_date", "market", "code", "shares"), ("account",)
        ),
        ChangeRule(
            "wb_unit_risk_override",
            (
                "trading_mode",
                "total_position_pct",
                "trading_date",
                "locked_today",
                "updated_at",
                "note",
                "until_cleared",
            ),
            ("account",),
        ),
        ChangeRule(
            "wb_unit_risk_constraint",
            (
                "trading_mode",
                "total_position_pct",
                "validity",
                "trading_date",
                "run_id",
                "updated_at",
                "label",
                "permanent_mode",
                "permanent_cap",
                "permanent_label",
            ),
            ("account",),
        ),
    ),
)


def _save_lot_consumptions(conn: Connection, consumptions: tuple[LotConsumption, ...]) -> None:
    if consumptions:
        conn.executemany(
            "UPDATE wb_lot SET shares=?,amount=?,fee=? WHERE id=?",
            (
                (item.remaining_shares, str(item.remaining_amount), str(item.remaining_fee), item.lot_id)
                for item in consumptions
            ),
        )


def _decode_risk_constraint(row: tuple[object, ...]) -> UnitRiskConstraint:
    (
        uid,
        wf_id,
        entry_id,
        mode,
        cap,
        validity,
        day,
        run_id,
        updated,
        label,
        permanent_mode,
        permanent_cap,
        permanent_label,
    ) = row
    return UnitRiskConstraint(
        unit_id=str(uid),
        workflow_id=str(wf_id),
        entry_id=str(entry_id),
        trading_mode=cast(TradingMode, mode),
        total_position_pct=Decimal(str(cap)) if cap is not None else None,
        validity=cast(RiskConstraintValidity, validity),
        trading_date=date.fromisoformat(str(day)),
        run_id=str(run_id) if run_id is not None else None,
        updated_at=datetime.fromisoformat(str(updated)),
        label=str(label),
        permanent_mode=cast(TradingMode | None, permanent_mode),
        permanent_cap=Decimal(str(permanent_cap)) if permanent_cap is not None else None,
        permanent_label=str(permanent_label),
    )


class PortfolioStore:
    """
    资产归属、账本记账与预占的类型化存储访问接口；封装明细查询、稳定排序、十进制聚合与多行原子写入，不暴露表名、SQL 或底层连接。
    """

    def list_units(
        self,
        tx: ReadTx,
        unit_ids: tuple[str, ...] = (),
        *,
        environment: TradingEnvironment | None = None,
    ) -> tuple[UnitRecord, ...]:
        """
        按稳定入库顺序返回交易单元基础记录；unit_ids 为空时返回账户内全部单元，可按交易环境筛选。

        :param tx: 调用方提供的活动只读或写事务句柄。
        :param unit_ids: 可选的单元身份过滤元组；空元组表示不过滤。
        :param environment: 可选的交易环境筛选（live 或 simulated）。
        :return: 按创建顺序排列的 UnitRecord 元组。
        """
        conn = _read_conn(tx)
        return tuple(
            UnitRecord(
                uid,
                _UNIT_CONFIG.validate_json(config),
                bool(archived),
                Decimal(cash),
                unit_env,
                _FEE_RULE.validate_json(fee) if fee else None,
                cycle_id,
            )
            for uid, config, archived, cash, unit_env, fee, cycle_id in conn.execute(
                "SELECT u.id,u.config,u.archived,u.cash,u.environment,u.fee_rule,c.id FROM wb_unit u "
                "LEFT JOIN wb_cycle c ON c.unit_id=u.id AND c.ended IS NULL ORDER BY u.rowid"
            )
            if (not unit_ids or uid in unit_ids) and (environment is None or unit_env == environment)
        )

    def get_unit_cash(self, tx: ReadTx, unit_id: str) -> Decimal:
        """
        读取单个已存在交易单元的当前现金余额（元）。

        :param tx: 调用方提供的活动事务句柄。
        :param unit_id: 目标交易单元身份。
        :return: 单元现金余额（元）。
        """
        row = _read_conn(tx).execute("SELECT cash FROM wb_unit WHERE id=?", (unit_id,)).fetchone()
        return Decimal(row[0])

    def list_unit_cashes(self, tx: ReadTx) -> dict[str, Decimal]:
        """
        按稳定入库顺序返回实盘单元的现金映射（元），用于人工成交分摊的稳定平局次序。

        :param tx: 调用方提供的活动事务句柄。
        :return: 保持创建顺序的 unit_id 到现金余额映射。
        """
        return {
            uid: Decimal(cash)
            for uid, cash in _read_conn(tx).execute(
                "SELECT id,cash FROM wb_unit WHERE environment='live' ORDER BY rowid"
            )
        }

    def total_unit_cash(self, tx: ReadTx) -> Decimal:
        """
        使用十进制累加全部已归属交易单元的现金合计（元）。

        :param tx: 调用方提供的活动事务句柄。
        :return: 全部实盘单元现金总额（元）。
        """
        return sum(self.list_unit_cashes(tx).values(), _ZERO)

    def create_unit(
        self,
        tx: WriteTx,
        unit_id: str,
        config: UnitConfig,
        *,
        environment: TradingEnvironment = "live",
        cash: Decimal = _ZERO,
        fee_rule: FeeRule | None = None,
    ) -> None:
        """
        创建未归档的交易单元，固定其交易环境与初始现金。

        :param tx: 调用方提供的活动写事务句柄。
        :param unit_id: 新单元稳定身份。
        :param config: 已校验的单元配置。
        """
        _write_conn(tx).execute(
            "INSERT INTO wb_unit VALUES(?,?,0,?,?,?)",
            (
                unit_id,
                canonical_json(config, adapter=_UNIT_CONFIG),
                str(cash),
                environment,
                canonical_json(fee_rule, adapter=_FEE_RULE) if fee_rule else None,
            ),
        )

    def start_cycle(self, tx: WriteTx, unit_id: str, cycle_id: str, at: datetime, cash: Decimal) -> None:
        """
        记录模拟周期的初始资金与开始时点。
        """
        conn = _write_conn(tx)
        conn.execute("INSERT INTO wb_cycle VALUES(?,?,?,?,NULL,NULL)", (cycle_id, unit_id, at.isoformat(), str(cash)))
        conn.execute("UPDATE wb_unit SET cash=? WHERE id=?", (str(cash), unit_id))

    def end_cycle(self, tx: WriteTx, cycle_id: str, at: datetime, cash: Decimal) -> None:
        """
        固定结束时间与期末现金，保留周期明细。
        """
        _write_conn(tx).execute(
            "UPDATE wb_cycle SET ended=?,closing_cash=? WHERE id=?", (at.isoformat(), str(cash), cycle_id)
        )

    def current_simulation_order(self, tx: ReadTx, order_id: str, plan: Plan) -> bool:
        """
        模拟成交须精确对应单元当前周期内尚有余量的计划和原单。
        """
        return (
            _read_conn(tx)
            .execute(
                "SELECT 1 FROM wb_reservation r JOIN wb_cycle c ON r.cycle_id=c.id "
                "WHERE r.order_id=? AND r.plan_id=? AND c.unit_id=? AND c.id=? AND c.ended IS NULL AND r.status='active'",
                (order_id, plan.plan_id, plan.position.unit_id, plan.cycle_id),
            )
            .fetchone()
            is not None
        )

    def adjust_cash(self, tx: WriteTx, unit_id: str, cycle_id: str, adjustment: CashAdjustment) -> None:
        """
        在同一事务中更新单元资金并记入所属模拟周期流水。
        """
        conn = _write_conn(tx)
        conn.execute("UPDATE wb_unit SET cash=? WHERE id=?", (str(adjustment.balance), unit_id))
        conn.execute(
            "INSERT INTO wb_adjustment VALUES(?,?,?,?)",
            (cycle_id, adjustment.adjusted_at.isoformat(), str(adjustment.amount), str(adjustment.balance)),
        )

    def list_cycles(self, tx: ReadTx, unit_id: str) -> tuple[SimulationCycle, ...]:
        """
        按周期倒序汇总本单元流水和交易盈亏。
        """
        conn = _read_conn(tx)
        adjustments: defaultdict[str, list[CashAdjustment]] = defaultdict(list)
        for cid, at, amount, balance in conn.execute(
            "SELECT cycle_id,adjusted,amount,balance FROM wb_adjustment "
            "WHERE cycle_id IN (SELECT id FROM wb_cycle WHERE unit_id=?) ORDER BY rowid",
            (unit_id,),
        ):
            adjustments[cid].append(CashAdjustment(datetime.fromisoformat(at), Decimal(amount), Decimal(balance)))
        trades: defaultdict[str, list[SimulationTrade]] = defaultdict(list)
        realized: defaultdict[str, Decimal] = defaultdict(Decimal)
        for cid, raw_plan, evidence, fee, removed in conn.execute(
            "SELECT r.cycle_id,r.plan,p.evidence,p.fee,p.cost_removed FROM wb_posting p "
            "JOIN wb_reservation r ON r.order_id=p.order_id WHERE r.unit_id=? AND r.cycle_id IS NOT NULL "
            "ORDER BY p.rowid",
            (unit_id,),
        ):
            plan = _PLAN.validate_json(raw_plan)
            fill = _FILL.validate_json(evidence)
            trades[cid].append(
                SimulationTrade(
                    fill.order_id,
                    fill.fill_id,
                    fill.trading_date,
                    plan.position.security,
                    plan.side,
                    fill.shares,
                    fill.amount,
                    Decimal(fee),
                )
            )
            if plan.side == "sell":
                realized[cid] += fill.amount - Decimal(fee) - Decimal(removed)
        return tuple(
            SimulationCycle(
                cid,
                datetime.fromisoformat(started),
                datetime.fromisoformat(ended) if ended else None,
                Decimal(initial),
                Decimal(cash),
                sum((a.amount for a in adjustments[cid]), _ZERO),
                realized[cid],
                tuple(adjustments[cid]),
                tuple(trades[cid]),
            )
            for cid, started, ended, initial, cash in conn.execute(
                "SELECT c.id,c.started,c.ended,c.initial_cash,coalesce(c.closing_cash,u.cash) FROM wb_cycle c JOIN wb_unit u ON c.unit_id=u.id "
                "WHERE c.unit_id=? ORDER BY c.rowid DESC",
                (unit_id,),
            )
        )

    def update_unit_fee(self, tx: WriteTx, unit_id: str, rule: FeeRule) -> None:
        """
        只替换指定虚拟单元的费用规则。
        """
        _write_conn(tx).execute(
            "UPDATE wb_unit SET fee_rule=? WHERE id=?", (canonical_json(rule, adapter=_FEE_RULE), unit_id)
        )

    def update_unit_config(self, tx: WriteTx, unit_id: str, config: UnitConfig) -> None:
        """
        更新交易单元配置；配置语义不变时写入规范化 JSON 避免误发变更通知。

        :param tx: 调用方提供的活动写事务句柄。
        :param unit_id: 目标单元身份。
        :param config: 已校验的新配置。
        """
        _write_conn(tx).execute(
            "UPDATE wb_unit SET config=? WHERE id=?", (canonical_json(config, adapter=_UNIT_CONFIG), unit_id)
        )

    def archive_unit(self, tx: WriteTx, unit_id: str) -> None:
        """
        将指定交易单元标记为已归档。

        :param tx: 调用方提供的活动写事务句柄。
        :param unit_id: 目标单元身份。
        """
        _write_conn(tx).execute("UPDATE wb_unit SET archived=1 WHERE id=?", (unit_id,))

    def return_unit_cash(self, tx: WriteTx, unit_id: str, new_unit_cash: Decimal, returned_amount: Decimal) -> None:
        """
        原子扣减交易单元现金，并在未分配现金账本已初始化时同步加回未分配现金。

        :param tx: 调用方提供的活动写事务句柄。
        :param unit_id: 转出单元身份。
        :param new_unit_cash: 扣减后的单元现金余额（元）。
        :param returned_amount: 转回未分配的现金金额（元）。
        """
        conn = _write_conn(tx)
        conn.execute("UPDATE wb_unit SET cash=? WHERE id=?", (str(new_unit_cash), unit_id))
        external = conn.execute("SELECT cash FROM wb_external_cash WHERE id=1").fetchone()
        if external is not None:
            conn.execute(
                "UPDATE wb_external_cash SET cash=? WHERE id=1", (str(Decimal(external[0]) + returned_amount),)
            )

    def list_fill_fees(self, tx: ReadTx, fill_ids: Sequence[str] = ()) -> dict[str, Decimal]:
        """
        读取已入账成交对应的累计费用增量映射（元）；fill_ids 为空时返回全部记账成交费用。

        :param tx: 调用方提供的活动只读或写事务句柄。
        :param fill_ids: 可选的本地成交身份过滤序列。
        :return: fill_id 到费用金额（元）的映射。
        """
        conn = _read_conn(tx)
        if not fill_ids:
            rows = conn.execute("SELECT fill_id, fee FROM wb_posting")
        else:
            unique = tuple(dict.fromkeys(fill_ids))
            placeholders = ",".join("?" for _ in unique)
            rows = conn.execute(f"SELECT fill_id, fee FROM wb_posting WHERE fill_id IN ({placeholders})", unique)
        return {str(fid): Decimal(fee) for fid, fee in rows}

    def list_ledger_postings(self, tx: ReadTx, unit_ids: Sequence[str] = ()) -> tuple[LedgerPosting, ...]:
        """
        按入账次序读取活动账本的已入账成交明细（实盘取全部历史，模拟取当前未结束周期）。

        :param tx: 调用方提供的活动只读或写事务句柄。
        :param unit_ids: 可选单元身份过滤序列；为空时返回全部单元。
        :return: 按入账先后排序的 LedgerPosting 元组。
        """
        conn = _read_conn(tx)
        args: list[str] = []
        unit_clause = ""
        if unit_ids:
            unique_units = tuple(dict.fromkeys(unit_ids))
            placeholders = ",".join("?" for _ in unique_units)
            unit_clause = f" AND r.unit_id IN ({placeholders})"
            args.extend(unique_units)
        rows = conn.execute(
            "SELECT p.fill_id, p.order_id, r.plan_id, r.unit_id, r.cycle_id, r.plan, p.evidence, p.fee, p.cost_removed "
            "FROM wb_posting p "
            "JOIN wb_reservation r ON r.order_id=p.order_id "
            "LEFT JOIN wb_cycle c ON c.id=r.cycle_id "
            f"WHERE (r.cycle_id IS NULL OR c.ended IS NULL){unit_clause} "
            "ORDER BY p.rowid",
            args,
        )
        postings: list[LedgerPosting] = []
        for fill_id, order_id, plan_id, uid, cycle_id, raw_plan, raw_evidence, fee, removed in rows:
            plan_data = json.loads(raw_plan)
            fill_data = json.loads(raw_evidence)
            sec_data = plan_data["position"]["security"]
            rule_data = plan_data.get("rule") or {}
            fee_rule_data = plan_data.get("fee_rule") or {}
            occurred_raw = fill_data.get("occurred_at")
            confirmation_raw = rule_data.get("confirmation", "manual")
            confirmation: Literal["manual", "auto"] = "auto" if confirmation_raw == "auto" else "manual"
            postings.append(
                LedgerPosting(
                    fill_id=str(fill_id),
                    order_id=str(order_id),
                    plan_id=str(plan_id),
                    unit_id=str(uid),
                    cycle_id=str(cycle_id) if cycle_id is not None else None,
                    environment=cast(TradingEnvironment, plan_data.get("environment", "live")),
                    security=Security(
                        cast(Literal["SH", "SZ"], sec_data["market"]),
                        str(sec_data["code"]),
                        sec_data.get("name"),
                    ),
                    side=cast(Side, plan_data["side"]),
                    trading_date=date.fromisoformat(str(fill_data["trading_date"])),
                    shares=int(fill_data["shares"]),
                    amount=Decimal(str(fill_data["amount"])),
                    fee=Decimal(str(fee)),
                    cost_removed=Decimal(str(removed)),
                    batch_id=str(plan_data.get("batch_id", "")),
                    main_node_id=str(plan_data.get("main_node_id", "")),
                    limit_price=Decimal(str(plan_data.get("limit_price", "0"))),
                    confirmation=confirmation,
                    commission_rate=Decimal(str(fee_rule_data.get("commission_rate", "0"))),
                    minimum_commission=Decimal(str(fee_rule_data.get("minimum_commission", "0"))),
                    occurred_at=datetime.fromisoformat(str(occurred_raw)) if occurred_raw else None,
                    broker_fill_id=str(fill_data.get("broker_fill_id") or fill_data.get("fill_id") or ""),
                )
            )
        return tuple(postings)

    def list_active_cycle_baselines(self, tx: ReadTx, unit_ids: Sequence[str] = ()) -> dict[str, ActiveCycleBaseline]:
        """
        单次聚合读取虚拟单元当前未结束模拟周期的初始资金与净追加资金，用于计算净值与收益率基准。

        :param tx: 调用方提供的活动只读或写事务句柄。
        :param unit_ids: 可选单元身份过滤序列；为空时返回全部未结束模拟周期基准。
        :return: unit_id 到 ActiveCycleBaseline 的映射。
        """
        conn = _read_conn(tx)
        args: list[str] = []
        unit_clause = ""
        if unit_ids:
            unique_units = tuple(dict.fromkeys(unit_ids))
            placeholders = ",".join("?" for _ in unique_units)
            unit_clause = f" AND c.unit_id IN ({placeholders})"
            args.extend(unique_units)
        cycles = conn.execute(
            f"SELECT c.unit_id, c.id, c.started, c.initial_cash FROM wb_cycle c WHERE c.ended IS NULL{unit_clause}",
            args,
        ).fetchall()
        if not cycles:
            return {}
        cycle_ids = tuple(str(cid) for _, cid, _, _ in cycles)
        placeholders = ",".join("?" for _ in cycle_ids)
        adj_totals: defaultdict[str, Decimal] = defaultdict(lambda: _ZERO)
        for cid, amount in conn.execute(
            f"SELECT cycle_id, amount FROM wb_adjustment WHERE cycle_id IN ({placeholders})",
            cycle_ids,
        ):
            adj_totals[str(cid)] += Decimal(str(amount))
        return {
            str(uid): ActiveCycleBaseline(
                unit_id=str(uid),
                cycle_id=str(cid),
                started_at=datetime.fromisoformat(str(started)),
                initial_cash=Decimal(str(initial)),
                net_adjustment=adj_totals[str(cid)],
            )
            for uid, cid, started, initial in cycles
        }

    def sum_cycle_adjustments_on_date(self, tx: ReadTx, cycle_id: str, trading_date: date) -> Decimal:
        """
        汇总指定模拟周期在目标北京时间自然日内发生的资金调整净额（元）。
        """
        total = _ZERO
        for adjusted, amount in _read_conn(tx).execute(
            "SELECT adjusted, amount FROM wb_adjustment WHERE cycle_id=?",
            (cycle_id,),
        ):
            if datetime.fromisoformat(str(adjusted)).astimezone(BEIJING).date() == trading_date:
                total += Decimal(str(amount))
        return total

    def read_change_revisions(self, tx: ReadTx) -> dict[ChangeTopic, int]:
        """
        读取当前只读或写事务快照内的全部主题变更版本号，供上层分析快照一致性校验。

        :param tx: 调用方提供的活动事务句柄。
        :return: 变更主题到整数版本号的映射。
        """
        return change_revisions(_read_conn(tx))

    def list_active_lots(self, tx: ReadTx, unit_ids: tuple[str, ...] = ()) -> tuple[Lot, ...]:
        """
        按买入日及入账次序返回仍有剩余份额的单元持仓批次；已清仓批次不返回。

        :param tx: 调用方提供的活动事务句柄。
        :param unit_ids: 可选的单元身份过滤元组；空元组表示返回全部单元批次。
        :return: 按 FIFO 次序排列的 Lot 元组。
        """
        return tuple(
            Lot(
                lid,
                PositionKey(uid, Security(market, code, name)),
                date.fromisoformat(day),
                qty,
                Decimal(amount),
                Decimal(fee),
                fill,
            )
            for lid, uid, market, code, name, day, qty, amount, fee, fill in _read_conn(tx).execute(
                "SELECT l.id,l.unit_id,l.market,l.code,l.name,l.bought,l.shares,l.amount,l.fee,l.fill_id FROM wb_lot l "
                "LEFT JOIN wb_posting p ON p.fill_id=l.fill_id LEFT JOIN wb_reservation r ON r.order_id=p.order_id "
                "LEFT JOIN wb_cycle c ON c.id=r.cycle_id WHERE l.shares>0 AND c.ended IS NULL ORDER BY l.bought,l.rowid"
            )
            if not unit_ids or uid in unit_ids
        )

    def list_active_unit_reservations(self, tx: ReadTx, unit_ids: tuple[str, ...] = ()) -> tuple[Reservation, ...]:
        """
        仅按索引条件查询状态为 active 的原单预占记录，避免扫描历史已消耗或已释放预占。

        :param tx: 调用方提供的活动事务句柄。
        :param unit_ids: 可选的单元身份过滤元组；空元组表示全部单元。
        :return: 活动状态的 Reservation 元组。
        """
        conn = _read_conn(tx)
        args: list[str] = []
        unit_clause = ""
        if unit_ids:
            unique_units = tuple(dict.fromkeys(unit_ids))
            placeholders = ",".join("?" for _ in unique_units)
            unit_clause = f" AND unit_id IN ({placeholders})"
            args.extend(unique_units)
        return tuple(
            Reservation(rid, order, PositionKey(uid, Security(market, code, name)), Decimal(cash), shares, status)
            for rid, order, uid, market, code, name, cash, shares, status in conn.execute(
                "SELECT id,order_id,unit_id,market,code,name,cash,shares,status "
                f"FROM wb_reservation WHERE status='active'{unit_clause} ORDER BY rowid",
                args,
            )
        )

    def list_reservations(self, tx: ReadTx, unit_ids: tuple[str, ...] = ()) -> tuple[Reservation, ...]:
        """
        按稳定入账次序返回全部状态的原单预占记录。

        :param tx: 调用方提供的活动事务句柄。
        :param unit_ids: 可选的单元身份过滤元组；空元组表示全部单元。
        :return: 按创建顺序排列的 Reservation 元组。
        """
        return tuple(
            Reservation(rid, order, PositionKey(uid, Security(market, code, name)), Decimal(cash), shares, status)
            for rid, order, uid, market, code, name, cash, shares, status in _read_conn(tx).execute(
                "SELECT id,order_id,unit_id,market,code,name,cash,shares,status FROM wb_reservation ORDER BY rowid"
            )
            if not unit_ids or uid in unit_ids
        )

    def list_active_reservations(self, tx: ReadTx, *, exclude_order_id: str | None = None) -> tuple[Reservation, ...]:
        """
        按稳定入账次序返回当前处于 active 状态的在途预占记录。

        :param tx: 调用方提供的活动事务句柄。
        :param exclude_order_id: 可选的排除原单身份（用于发送前复查时排除本原单自身占用）。
        :return: 活动预占元组。
        """
        return tuple(
            Reservation(rid, order, PositionKey(uid, Security(market, code, name)), Decimal(cash), shares, status)
            for rid, order, uid, market, code, name, cash, shares, status in _read_conn(tx).execute(
                "SELECT id,order_id,unit_id,market,code,name,cash,shares,status "
                "FROM wb_reservation WHERE status='active' AND cycle_id IS NULL ORDER BY rowid"
            )
            if exclude_order_id is None or order != exclude_order_id
        )

    def get_active_reservation_for_plan(self, tx: ReadTx, order_id: str, plan_id: str) -> tuple[Decimal, int] | None:
        """
        查询指定原单与固定计划对应的活动预占金额（元）与股数。

        :param tx: 调用方提供的活动事务句柄。
        :param order_id: 本地原单身份。
        :param plan_id: 对应固定计划身份。
        :return: 存在活动预占时返回 (预占现金元, 预占股数)，否则返回 None。
        """
        row = (
            _read_conn(tx)
            .execute(
                "SELECT cash,shares FROM wb_reservation WHERE order_id=? AND plan_id=? AND status='active'",
                (order_id, plan_id),
            )
            .fetchone()
        )
        return (Decimal(row[0]), row[1]) if row is not None else None

    def create_reservation(self, tx: WriteTx, reservation: Reservation, plan: Plan) -> None:
        """
        为固定计划与原单写入一条新的活动预占记录。

        :param tx: 调用方提供的活动写事务句柄。
        :param reservation: 预占记录（状态须为 active）。
        :param plan: 绑定的固定交易计划快照。
        """
        pos = reservation.position
        _write_conn(tx).execute(
            "INSERT INTO wb_reservation VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                reservation.reservation_id,
                reservation.order_id,
                plan.plan_id,
                canonical_json(plan, adapter=_PLAN),
                pos.unit_id,
                pos.security.market,
                pos.security.code,
                pos.security.name,
                str(reservation.cash),
                reservation.shares,
                reservation.status,
                plan.cycle_id,
            ),
        )

    def record_fill_settlement(
        self,
        tx: WriteTx,
        *,
        unit_id: str,
        unit_cash: Decimal,
        fill: Fill,
        fee: Decimal,
        cost_removed: Decimal,
        new_lot: Lot | None,
        lot_consumptions: tuple[LotConsumption, ...],
        reserved_cash: Decimal,
        reserved_shares: int,
        reservation_status: Literal["active", "consumed"],
    ) -> None:
        """
        在同一写事务内原子落盘一笔成交核算：批次增减、单元现金、记账凭证与预占余量更新。

        :param tx: 调用方提供的活动写事务句柄。
        :param unit_id: 成交归属的交易单元身份。
        :param unit_cash: 核算后的单元现金余额（元）。
        :param fill: 已校验的成交明细。
        :param fee: 本笔成交分摊到的累计差额费用（元）。
        :param cost_removed: 卖出扣减的含费成本（元）；买入为零。
        :param new_lot: 买入成交新建的持仓批次；卖出为 None。
        :param lot_consumptions: 卖出成交按 FIFO 扣减的批次更新项；买入为空元组。
        :param reserved_cash: 更新后的剩余买入预占资金（元）。
        :param reserved_shares: 更新后的剩余卖出预占股数。
        :param reservation_status: 更新后的预占状态（active 或 consumed）。
        """
        conn = _write_conn(tx)
        if new_lot is not None:
            conn.execute(
                "INSERT INTO wb_lot VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    new_lot.lot_id,
                    new_lot.position.unit_id,
                    new_lot.position.security.market,
                    new_lot.position.security.code,
                    new_lot.position.security.name,
                    new_lot.trading_date.isoformat(),
                    new_lot.remaining_shares,
                    str(new_lot.remaining_amount),
                    str(new_lot.remaining_fee),
                    new_lot.fill_id,
                ),
            )
        _save_lot_consumptions(conn, lot_consumptions)
        conn.execute("UPDATE wb_unit SET cash=? WHERE id=?", (str(unit_cash), unit_id))
        conn.execute(
            "INSERT INTO wb_posting VALUES(?,?,?,?,?)",
            (fill.fill_id, fill.order_id, _FILL.dump_json(fill).decode(), str(fee), str(cost_removed)),
        )
        conn.execute(
            "UPDATE wb_reservation SET cash=?,shares=?,status=? WHERE order_id=?",
            (str(reserved_cash), reserved_shares, reservation_status, fill.order_id),
        )

    def release_reservation(self, tx: WriteTx, order_id: str) -> bool:
        """
        释放指定原单的未成交预占余量；已释放或已消耗时保持幂等无写入。

        :param tx: 调用方提供的活动写事务句柄。
        :param order_id: 本地原单身份。
        :return: 找到原单预占记录返回 True，找不到返回 False。
        """
        conn = _write_conn(tx)
        row = conn.execute("SELECT status FROM wb_reservation WHERE order_id=?", (order_id,)).fetchone()
        if row is None:
            return False
        if row[0] == "active":
            conn.execute("UPDATE wb_reservation SET cash='0',shares=0,status='released' WHERE order_id=?", (order_id,))
        return True

    def get_fee_rule(self, tx: ReadTx) -> FeeRule | None:
        """
        读取已保存的账户费用规则；未配置时返回 None。

        :param tx: 调用方提供的活动事务句柄。
        :return: 账户费用规则，或未设置时为 None。
        """
        row = _read_conn(tx).execute("SELECT rule FROM wb_fee_rule WHERE id=1").fetchone()
        return _FEE_RULE.validate_json(row[0]) if row is not None else None

    def save_fee_rule(self, tx: WriteTx, rule: FeeRule) -> None:
        """
        保存后续计划与外部成交使用的账户费用规则。

        :param tx: 调用方提供的活动写事务句柄。
        :param rule: 已校验的账户费用规则。
        """
        _write_conn(tx).execute(
            "INSERT INTO wb_fee_rule VALUES(1,?) ON CONFLICT(id) DO UPDATE SET rule=excluded.rule",
            (canonical_json(rule, adapter=_FEE_RULE),),
        )

    def list_unit_differences(self, tx: ReadTx) -> dict[str, tuple[UnitBlocker, ...]]:
        """
        按稳定排序读取各交易单元当前的账本差异阻断列表。

        :param tx: 调用方提供的活动事务句柄。
        :return: unit_id 到有序 UnitBlocker 元组的映射。
        """
        grouped: defaultdict[str, list[UnitBlocker]] = defaultdict(list)
        for uid, code, market, security_code, name in _read_conn(tx).execute(
            "SELECT unit_id,reason_code,market,security_code,name FROM wb_difference ORDER BY reason_code,market,security_code"
        ):
            grouped[uid].append(
                difference_blocker(cast(DifferenceCode, code), _difference_security(market, security_code, name))
            )
        return {uid: tuple(items) for uid, items in grouped.items()}

    def replace_unit_differences(self, tx: WriteTx, differences: Mapping[str, Sequence[UnitBlocker]]) -> None:
        """
        按差异集合增量同步各交易单元的账本差异阻断记录；集合未变化时不写入表，避免虚假变更通知。

        :param tx: 调用方提供的活动写事务句柄。
        :param differences: 最新核对得到的 unit_id 到差异列表映射。
        """
        conn = _write_conn(tx)
        incoming = {_difference_row(uid, b) for uid, blockers in differences.items() for b in blockers}
        existing = set(conn.execute("SELECT unit_id,reason_code,market,security_code,name FROM wb_difference"))
        if incoming == existing:
            return
        to_delete = existing - incoming
        to_insert = incoming - existing
        if to_delete:
            conn.executemany(
                "DELETE FROM wb_difference WHERE unit_id=? AND reason_code=? AND market=? AND security_code=?",
                (row[:4] for row in to_delete),
            )
        if to_insert:
            conn.executemany("INSERT INTO wb_difference VALUES(?,?,?,?,?)", to_insert)

    def create_allocation_preview(self, tx: WriteTx, view: AllocationView) -> None:
        """
        保存资产归属预览记录及预览所用快照的采集时间。

        :param tx: 调用方提供的活动写事务句柄。
        :param view: 状态为 preview 的归属预览视图。
        """
        _write_conn(tx).execute(
            "INSERT INTO wb_allocation(id,body,snapshot_received_at,status,confirmed_snapshot) VALUES(?,?,?,?,NULL)",
            _allocation_values(view),
        )

    def get_allocation(self, tx: ReadTx, allocation_id: str) -> AllocationView | None:
        """
        按归属身份读取归属预览或已确认视图，不跨表关联账户快照表。

        :param tx: 调用方提供的活动事务句柄。
        :param allocation_id: 归属预览稳定身份。
        :return: AllocationView，不存在时返回 None。
        """
        row = (
            _read_conn(tx)
            .execute(
                "SELECT body,snapshot_received_at,status FROM wb_allocation WHERE id=?",
                (allocation_id,),
            )
            .fetchone()
        )
        if row is None:
            return None
        return _allocation_view(allocation_id, row[0], row[1], row[2])

    def apply_allocation_confirmation(
        self,
        tx: WriteTx,
        *,
        allocation_id: str,
        confirmed_snapshot_id: str,
        unit_id: str,
        new_unit_cash: Decimal,
        new_lots: tuple[Lot, ...],
        new_external_cash: Decimal,
        external_lot_deductions: tuple[ExternalLotDeduction, ...],
    ) -> None:
        """
        在同一写事务内原子确认资产归属：增加单元现金与批次、扣减未分配资产并将归属标记为已确认。

        :param tx: 调用方提供的活动写事务句柄。
        :param allocation_id: 待确认归属身份。
        :param confirmed_snapshot_id: 确认所依据的账户快照身份。
        :param unit_id: 目标交易单元身份。
        :param new_unit_cash: 归属后的单元现金余额（元）。
        :param new_lots: 归属导入的新单元批次集合。
        :param new_external_cash: 扣减后的未分配现金余额（元）。
        :param external_lot_deductions: 需要扣减的未分配批次股数集合。
        """
        conn = _write_conn(tx)
        conn.execute("UPDATE wb_unit SET cash=? WHERE id=?", (str(new_unit_cash), unit_id))
        if new_lots:
            conn.executemany(
                "INSERT INTO wb_lot VALUES(?,?,?,?,?,?,?,?,?,NULL)",
                (
                    (
                        lot.lot_id,
                        lot.position.unit_id,
                        lot.position.security.market,
                        lot.position.security.code,
                        lot.position.security.name,
                        lot.trading_date.isoformat(),
                        lot.remaining_shares,
                        str(lot.remaining_amount),
                        str(lot.remaining_fee),
                    )
                    for lot in new_lots
                ),
            )
        conn.execute("UPDATE wb_external_cash SET cash=? WHERE id=1", (str(new_external_cash),))
        if external_lot_deductions:
            conn.executemany(
                "UPDATE wb_external_lot SET shares=shares-? WHERE id=?",
                ((item.deduct_shares, item.lot_id) for item in external_lot_deductions),
            )
        conn.execute(
            "UPDATE wb_allocation SET status='confirmed',confirmed_snapshot=? WHERE id=?",
            (confirmed_snapshot_id, allocation_id),
        )

    def get_external_cash(self, tx: ReadTx) -> Decimal | None:
        """
        读取未分配现金账本余额（元）；尚未建立未分配基准时返回 None。

        :param tx: 调用方提供的活动事务句柄。
        :return: 未分配现金余额（元），未建基准时为 None。
        """
        row = _read_conn(tx).execute("SELECT cash FROM wb_external_cash WHERE id=1").fetchone()
        return Decimal(row[0]) if row is not None else None

    def set_external_cash(self, tx: WriteTx, cash: Decimal) -> None:
        """
        更新未分配现金账本余额（元）。

        :param tx: 调用方提供的活动写事务句柄。
        :param cash: 更新后的未分配现金余额（元）。
        """
        _write_conn(tx).execute("UPDATE wb_external_cash SET cash=? WHERE id=1", (str(cash),))

    def save_external_baseline(self, tx: WriteTx, cash: Decimal, lots: tuple[ExternalLotRecord, ...]) -> None:
        """
        首次建立未分配现金与未分配持仓批次基准。

        :param tx: 调用方提供的活动写事务句柄。
        :param cash: 初始未分配现金（元）。
        :param lots: 初始未分配持仓批次集合。
        """
        conn = _write_conn(tx)
        conn.execute("INSERT INTO wb_external_cash VALUES(1,?)", (str(cash),))
        if lots:
            conn.executemany(
                "INSERT INTO wb_external_lot VALUES(?,?,?,?,?,?)",
                (
                    (
                        lot.lot_id,
                        lot.security.market,
                        lot.security.code,
                        lot.security.name,
                        lot.bought.isoformat(),
                        lot.shares,
                    )
                    for lot in lots
                ),
            )

    def list_external_lots_for_consumption(
        self, tx: ReadTx, security: Security, day: date, *, mature: bool
    ) -> tuple[ExternalLotRecord, ...]:
        """
        按买入日及入账次序读取指定证券在判定日处于成熟（bought < day）或当日（bought >= day）的未分配批次。

        :param tx: 调用方提供的活动事务句柄。
        :param security: 目标证券。
        :param day: 北京时间判定日。
        :param mature: True 查询成熟可卖批次，False 查询当日不可卖批次。
        :return: 符合条件的未分配批次元组。
        """
        rows = _read_conn(tx).execute(
            "SELECT id,market,code,name,bought,shares FROM wb_external_lot "
            "WHERE market=? AND code=? AND (bought<?)=? AND shares>0 ORDER BY bought,rowid",
            (security.market, security.code, day.isoformat(), int(mature)),
        )
        return tuple(
            ExternalLotRecord(lid, Security(market, code, name), date.fromisoformat(bought), shares)
            for lid, market, code, name, bought, shares in rows
        )

    def get_external_order_fee_state(self, tx: ReadTx, reference: ExternalOrderRef) -> ExternalOrderFeeState | None:
        """
        读取外部人工委托已固定的累计成交金额与费用规则。

        :param tx: 调用方提供的活动事务句柄。
        :param reference: 外部委托稳定引用。
        :return: 已记录的累计计费状态，不存在时返回 None。
        """
        row = (
            _read_conn(tx)
            .execute("SELECT amount,rule FROM wb_external_order WHERE id=?", (_external_order_key(reference),))
            .fetchone()
        )
        if row is None:
            return None
        return ExternalOrderFeeState(Decimal(row[0]), _FEE_RULE.validate_json(row[1]))

    def record_external_order_fees(
        self, tx: WriteTx, entries: Sequence[tuple[ExternalOrderRef, Decimal, FeeRule]]
    ) -> None:
        """
        批量写入基准前外部委托的累计计费依据。

        :param tx: 调用方提供的活动写事务句柄。
        :param entries: (外部委托引用, 累计金额元, 费用规则) 三元组序列。
        """
        if not entries:
            return
        _write_conn(tx).executemany(
            "INSERT INTO wb_external_order VALUES(?,?,?)",
            (
                (_external_order_key(ref), str(amount), canonical_json(rule, adapter=_FEE_RULE))
                for ref, amount, rule in entries
            ),
        )

    def list_external_trades(self, tx: ReadTx) -> tuple[ExternalTrade, ...]:
        """
        按最近入账倒序返回全部已入账的外部人工成交及固定归属。

        :param tx: 调用方提供的活动事务句柄。
        :return: 倒序排列的 ExternalTrade 元组。
        """
        result: list[ExternalTrade] = []
        for identity, evidence, allocation in _read_conn(tx).execute(
            "SELECT id,evidence,allocation FROM wb_external_fill ORDER BY rowid DESC"
        ):
            fill = _EXTERNAL_FILL.validate_json(evidence)
            result.append(
                ExternalTrade(
                    identity,
                    fill.reference.order_date,
                    fill.reference.contract_number,
                    fill.fill_date,
                    fill.fill_id,
                    fill.security,
                    fill.side,
                    fill.occurred_at,
                    _EXTERNAL_ALLOCATIONS.validate_json(allocation),
                )
            )
        return tuple(result)

    def record_external_fill(
        self,
        tx: WriteTx,
        *,
        identity: str,
        fill: ExternalFill,
        allocations: tuple[ExternalAllocation, ...],
        cumulative_order_amount: Decimal,
        fee_rule: FeeRule,
        unit_cash_updates: tuple[tuple[str, Decimal], ...],
        new_external_cash: Decimal | None,
        new_external_lot: ExternalLotRecord | None,
        external_lot_deductions: tuple[ExternalLotDeduction, ...],
        unit_lot_consumptions: tuple[LotConsumption, ...],
    ) -> None:
        """
        在同一写事务内原子落盘一笔外部人工成交分摊：外部/单元批次增减、现金更新、外部委托累计计费与成交去重记录。

        :param tx: 调用方提供的活动写事务句柄。
        :param identity: 外部成交唯一身份（主键去重）。
        :param fill: 终端采集的外部成交证据。
        :param allocations: 本笔成交固定分摊结果。
        :param cumulative_order_amount: 含本笔在内的同委托累计成交金额（元）。
        :param fee_rule: 本委托固定的费用规则。
        :param unit_cash_updates: 待更新的 (unit_id, 新现金元) 列表。
        :param new_external_cash: 未分配现金更新后的余额（元）；无变化项时为 None。
        :param new_external_lot: 人工买入新建的未分配批次；卖出为 None。
        :param external_lot_deductions: 人工卖出扣减的未分配批次项。
        :param unit_lot_consumptions: 人工卖出按 FIFO 扣减的单元批次项。
        """
        conn = _write_conn(tx)
        if new_external_lot is not None:
            conn.execute(
                "INSERT INTO wb_external_lot VALUES(?,?,?,?,?,?)",
                (
                    new_external_lot.lot_id,
                    new_external_lot.security.market,
                    new_external_lot.security.code,
                    new_external_lot.security.name,
                    new_external_lot.bought.isoformat(),
                    new_external_lot.shares,
                ),
            )
        if external_lot_deductions:
            conn.executemany(
                "UPDATE wb_external_lot SET shares=shares-? WHERE id=?",
                ((item.deduct_shares, item.lot_id) for item in external_lot_deductions),
            )
        _save_lot_consumptions(conn, unit_lot_consumptions)
        if unit_cash_updates:
            conn.executemany(
                "UPDATE wb_unit SET cash=? WHERE id=?",
                ((str(cash), uid) for uid, cash in unit_cash_updates),
            )
        if new_external_cash is not None:
            conn.execute("UPDATE wb_external_cash SET cash=? WHERE id=1", (str(new_external_cash),))
        conn.execute(
            "INSERT INTO wb_external_order VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET amount=excluded.amount",
            (
                _external_order_key(fill.reference),
                str(cumulative_order_amount),
                canonical_json(fee_rule, adapter=_FEE_RULE),
            ),
        )
        conn.execute(
            "INSERT INTO wb_external_fill VALUES(?,?,?)",
            (
                identity,
                _EXTERNAL_FILL.dump_json(fill).decode(),
                _EXTERNAL_ALLOCATIONS.dump_json(allocations).decode(),
            ),
        )

    def account_book(self, tx: ReadTx, as_of: date) -> tuple[Decimal, dict[Security, AccountHolding]]:
        """
        聚合全部已归属单元与未分配账本的现金总额（元）及逐股持仓/成熟可卖份额（股）。

        :param tx: 调用方提供的活动事务句柄。
        :param as_of: 成熟可卖份额的北京时间判定日（买入日早于该日计为可卖）。
        :return: (账本总现金元, 证券到 AccountHolding 的映射)。
        """
        conn = _read_conn(tx)
        cash = self.total_unit_cash(tx) + (self.get_external_cash(tx) or _ZERO)
        shares: Counter[Security] = Counter()
        sellable: Counter[Security] = Counter()
        for market, code, name, bought, quantity in conn.execute(
            "SELECT * FROM (SELECT market,code,name,bought,shares FROM wb_lot WHERE shares>0 "
            "AND unit_id IN (SELECT id FROM wb_unit WHERE environment='live') UNION ALL "
            "SELECT market,code,name,bought,shares FROM wb_external_lot WHERE shares>0) "
            "ORDER BY name IS NULL, bought DESC"
        ):
            security = Security(market, code, name)
            shares[security] += quantity
            if date.fromisoformat(bought) < as_of:
                sellable[security] += quantity
        return cash, {
            security: AccountHolding(security, total, sellable[security]) for security, total in shares.items()
        }

    def latest_cash_sync(self, tx: ReadTx) -> CashSync | None:
        """
        读取最近一次未分配现金同步记录；尚未同步时返回 None。

        :param tx: 调用方提供的活动事务句柄。
        :return: 最近的 CashSync 记录，或 None。
        """
        row = _read_conn(tx).execute("SELECT body FROM wb_cash_sync ORDER BY id DESC LIMIT 1").fetchone()
        return _CASH_SYNC.validate_json(row[0]) if row is not None else None

    def record_cash_sync(self, tx: WriteTx, sync: CashSync) -> None:
        """
        追加保存一次未分配现金同步记录。

        :param tx: 调用方提供的活动写事务句柄。
        :param sync: 已完成的现金同步记录。
        """
        _write_conn(tx).execute("INSERT INTO wb_cash_sync(body) VALUES(?)", (canonical_json(sync, adapter=_CASH_SYNC),))

    def ensure_day_start_position(
        self,
        tx: WriteTx,
        *,
        unit_id: str,
        cycle_id: str | None,
        trading_date: date,
        security: Security,
        shares: int,
    ) -> None:
        """
        在当日首笔成交变更持仓前冻结该单元、周期与证券的日初持仓股数；已有快照时保持不变。

        :param tx: 调用方提供的活动写事务句柄。
        :param unit_id: 交易单元身份。
        :param cycle_id: 模拟周期身份；实盘为 None。
        :param trading_date: 北京时间交易日。
        :param security: 目标证券。
        :param shares: 首笔成交前的持仓总股数。
        """
        _write_conn(tx).execute(
            "INSERT OR IGNORE INTO wb_day_start_position(unit_id, cycle_id, trading_date, market, code, shares) "
            "VALUES(?,?,?,?,?,?)",
            (unit_id, cycle_id or "", trading_date.isoformat(), security.market, security.code, shares),
        )

    def list_day_start_positions(
        self,
        tx: ReadTx,
        unit_ids: tuple[str, ...],
        *,
        trading_date: date,
        active_cycles: Mapping[str, str | None],
    ) -> dict[PositionKey, int]:
        """
        读取指定交易日及各单元当前有效周期已冻结的日初持仓股数映射。

        :param tx: 调用方提供的活动事务句柄。
        :param unit_ids: 待查询交易单元身份元组；为空表示全部单元。
        :param trading_date: 北京时间交易日。
        :param active_cycles: 各单元当前活动模拟周期映射（实盘对应 None）。
        :return: PositionKey 到日初持仓股数的映射。
        """
        rows = _read_conn(tx).execute(
            "SELECT unit_id, cycle_id, market, code, shares FROM wb_day_start_position WHERE trading_date=?",
            (trading_date.isoformat(),),
        )
        result: dict[PositionKey, int] = {}
        scoped = set(unit_ids) if unit_ids else None
        for uid, cid, market, code, shares in rows:
            if scoped is not None and uid not in scoped:
                continue
            expected_cycle = active_cycles.get(uid) or ""
            if cid != expected_cycle:
                continue
            result[PositionKey(uid, Security(market, code))] = int(shares)
        return result

    def list_unit_risk_overrides(self, tx: ReadTx, unit_ids: tuple[str, ...] = ()) -> dict[str, UnitManualRiskOverride]:
        """
        读取指定单元（为空表示全部单元）已持久化的人工风控覆写记录。
        """
        conn = _read_conn(tx)
        args: list[str] = []
        where = ""
        if unit_ids:
            unique = tuple(dict.fromkeys(unit_ids))
            placeholders = ",".join("?" for _ in unique)
            where = f" WHERE unit_id IN ({placeholders})"
            args.extend(unique)
        rows = conn.execute(
            "SELECT unit_id, trading_mode, total_position_pct, trading_date, locked_today, updated_at, note, until_cleared "
            f"FROM wb_unit_risk_override{where}",
            args,
        )
        return {
            str(uid): UnitManualRiskOverride(
                trading_mode=cast(TradingMode | None, mode),
                total_position_pct=Decimal(str(cap)) if cap is not None else None,
                trading_date=date.fromisoformat(str(day)),
                locked_today=bool(locked),
                updated_at=datetime.fromisoformat(str(updated)),
                note=str(note),
                until_cleared=bool(until_cleared),
            )
            for uid, mode, cap, day, locked, updated, note, until_cleared in rows
        }

    def save_unit_risk_override(self, tx: WriteTx, unit_id: str, override: UnitManualRiskOverride) -> None:
        """
        写入或替换指定交易单元的人工风控覆写记录。
        """
        _write_conn(tx).execute(
            "INSERT INTO wb_unit_risk_override(unit_id, trading_mode, total_position_pct, trading_date, locked_today, updated_at, note, until_cleared) "
            "VALUES(?,?,?,?,?,?,?,?) "
            "ON CONFLICT(unit_id) DO UPDATE SET "
            "trading_mode=excluded.trading_mode, total_position_pct=excluded.total_position_pct, "
            "trading_date=excluded.trading_date, locked_today=excluded.locked_today, "
            "updated_at=excluded.updated_at, note=excluded.note, until_cleared=excluded.until_cleared",
            (
                unit_id,
                override.trading_mode,
                str(override.total_position_pct) if override.total_position_pct is not None else None,
                override.trading_date.isoformat(),
                int(override.locked_today),
                override.updated_at.isoformat(),
                override.note,
                int(override.until_cleared),
            ),
        )

    def delete_unit_risk_override(self, tx: WriteTx, unit_id: str) -> bool:
        """
        删除指定交易单元的人工风控覆写记录；返回是否实际删除了记录。
        """
        cursor = _write_conn(tx).execute("DELETE FROM wb_unit_risk_override WHERE unit_id=?", (unit_id,))
        return cursor.rowcount > 0

    def list_unit_risk_constraints(
        self, tx: ReadTx, unit_ids: tuple[str, ...] = ()
    ) -> dict[str, tuple[UnitRiskConstraint, ...]]:
        """
        按稳定顺序读取指定单元（为空表示全部单元）已持久化的工作流风控约束。
        """
        conn = _read_conn(tx)
        args: list[str] = []
        where = ""
        if unit_ids:
            unique = tuple(dict.fromkeys(unit_ids))
            placeholders = ",".join("?" for _ in unique)
            where = f" WHERE unit_id IN ({placeholders})"
            args.extend(unique)
        grouped: defaultdict[str, list[UnitRiskConstraint]] = defaultdict(list)
        for row in conn.execute(
            "SELECT unit_id, workflow_id, entry_id, trading_mode, total_position_pct, validity, trading_date, "
            f"run_id, updated_at, label, permanent_mode, permanent_cap, permanent_label FROM wb_unit_risk_constraint{where} ORDER BY unit_id, workflow_id, entry_id",
            args,
        ):
            constraint = _decode_risk_constraint(row)
            grouped[constraint.unit_id].append(constraint)
        return {uid: tuple(items) for uid, items in grouped.items()}

    def list_workflow_risk_constraints(self, tx: ReadTx, workflow_id: str) -> tuple[UnitRiskConstraint, ...]:
        """
        按稳定顺序读取指定工作流在所有交易单元上已持久化的风控约束记录。
        """
        rows = _read_conn(tx).execute(
            "SELECT unit_id, workflow_id, entry_id, trading_mode, total_position_pct, validity, trading_date, "
            "run_id, updated_at, label, permanent_mode, permanent_cap, permanent_label FROM wb_unit_risk_constraint WHERE workflow_id=? "
            "ORDER BY unit_id, entry_id",
            (workflow_id,),
        )
        return tuple(_decode_risk_constraint(row) for row in rows)

    def save_unit_risk_constraint(self, tx: WriteTx, constraint: UnitRiskConstraint) -> None:
        """
        写入或替换指定 `(unit_id, workflow_id, entry_id)` 的风控约束记录。
        """
        _write_conn(tx).execute(
            "INSERT INTO wb_unit_risk_constraint("
            "unit_id, workflow_id, entry_id, trading_mode, total_position_pct, validity, trading_date, run_id, updated_at, label, "
            "permanent_mode, permanent_cap, permanent_label) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(unit_id, workflow_id, entry_id) DO UPDATE SET "
            "trading_mode=excluded.trading_mode, total_position_pct=excluded.total_position_pct, "
            "validity=excluded.validity, trading_date=excluded.trading_date, "
            "run_id=excluded.run_id, updated_at=excluded.updated_at, label=excluded.label, "
            "permanent_mode=excluded.permanent_mode, permanent_cap=excluded.permanent_cap, permanent_label=excluded.permanent_label",
            (
                constraint.unit_id,
                constraint.workflow_id,
                constraint.entry_id,
                constraint.trading_mode,
                str(constraint.total_position_pct) if constraint.total_position_pct is not None else None,
                constraint.validity,
                constraint.trading_date.isoformat(),
                constraint.run_id,
                constraint.updated_at.isoformat(),
                constraint.label,
                constraint.permanent_mode,
                str(constraint.permanent_cap) if constraint.permanent_cap is not None else None,
                constraint.permanent_label,
            ),
        )

    def delete_unit_risk_constraint(self, tx: WriteTx, unit_id: str, workflow_id: str, entry_id: str) -> bool:
        """
        删除指定 `(unit_id, workflow_id, entry_id)` 的风控约束记录；返回是否实际删除了记录。
        """
        cursor = _write_conn(tx).execute(
            "DELETE FROM wb_unit_risk_constraint WHERE unit_id=? AND workflow_id=? AND entry_id=?",
            (unit_id, workflow_id, entry_id),
        )
        return cursor.rowcount > 0

    def expiring_unit_risk_dates(self, tx: ReadTx, today: date) -> dict[str, date]:
        """
        返回尚未完成跨日复位的单元及其上次有效交易日。
        """
        rows = _read_conn(tx).execute(
            "SELECT unit_id, MAX(trading_date) FROM ("
            "SELECT unit_id, trading_date FROM wb_unit_risk_override WHERE until_cleared=0 "
            "UNION ALL SELECT unit_id, trading_date FROM wb_unit_risk_constraint "
            "WHERE validity='trading_day' OR permanent_mode IS NOT NULL) WHERE trading_date!=? GROUP BY unit_id",
            (today.isoformat(),),
        )
        return {str(uid): date.fromisoformat(str(day)) for uid, day in rows}

    def prune_expired_unit_risk_state(self, tx: WriteTx, today: date) -> None:
        """
        清除非当前交易日的人工覆写与仅当日有效的过期风控约束，保留持续有效约束。
        """
        day = today.isoformat()
        conn = _write_conn(tx)
        conn.execute("DELETE FROM wb_unit_risk_override WHERE trading_date!=? AND until_cleared=0", (day,))
        conn.execute("DELETE FROM wb_unit_risk_constraint WHERE validity='trading_day' AND trading_date!=?", (day,))
        conn.execute(
            "UPDATE wb_unit_risk_constraint SET trading_mode=permanent_mode, total_position_pct=permanent_cap, "
            "label=permanent_label, permanent_mode=NULL, permanent_cap=NULL, permanent_label='' "
            "WHERE permanent_mode IS NOT NULL AND trading_date!=?",
            (day,),
        )
