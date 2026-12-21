"""
交易批次、规划决策、固定计划、原单、成交、证据、命令收据、资源拒单与终端账户绑定的集中存储定义及类型化访问接口。
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from sqlite3 import Connection, IntegrityError
from typing import Literal
from uuid import NAMESPACE_URL, uuid5

from pydantic import TypeAdapter

from contracts.common import BEIJING, Problem, Rejected, Security, Side
from contracts.data import BookLevel
from contracts.execution import (
    Batch,
    BookedFill,
    ExecutionFunnelRaw,
    FunnelPlanRow,
    OpenOrderSnapshot,
    Order,
    OrderEvidence,
    OrderSummary,
    Plan,
    PlanningSkip,
    SimulatedMatch,
)
from contracts.ledger import TradingEnvironment
from contracts.runtime import ReadTx, WriteTx

from .change_tracking import ChangeRule
from .schema import ResourceTrigger, SchemaComponent
from .tx import _read_conn, _write_conn

type PlanStatus = Literal["preview", "pending", "authorized", "invalid", "submitted"]
type ReconciliationStatus = Literal["tracking", "needs_evidence", "reconciled"]
type SendState = Literal["not_sent", "possibly_sent", "terminal_received"]
type ResourceRejectionState = Literal["pending", "checking", "checked"]
type SimBookSide = Literal["ask", "bid", "auction"]

_BATCH = TypeAdapter(Batch)
_PLAN = TypeAdapter(Plan)
_ORDER = TypeAdapter(Order)
_FILL = TypeAdapter(BookedFill)
_EVIDENCE = TypeAdapter(OrderEvidence)
_SIM_MATCH = TypeAdapter(SimulatedMatch)

_NOT_FOUND_MESSAGE = "指定的交易记录不存在"
_BOUND_ACCOUNT_ROW_ID = 1


def _bound_account_id(conn: Connection) -> str | None:
    row = conn.execute("SELECT account_id FROM ex_account WHERE id=?", (_BOUND_ACCOUNT_ROW_ID,)).fetchone()
    return None if row is None else str(row[0])


@dataclass(frozen=True)
class PlanningDecision:
    """
    同轮规划对单条交易意图的裁决记录；被阻挡或冲突时固定裁决所见的计划、原单或来源意图身份。
    """

    intent_id: str
    reason: str
    blocking_plan_id: str | None = None
    blocking_order_id: str | None = None
    conflicting_intent_ids: tuple[str, ...] = ()
    conflicting_node_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class BoundOrigin:
    """
    已绑定外部合同编号的原单来源记录，供终端冻结和活动证据关联本地原单与固定计划。
    """

    trading_date: date
    external_order_id: str
    order_id: str
    plan: Plan


@dataclass(frozen=True)
class OrderOrigin:
    """
    原单及其对应固定计划、原委托交易日与可选外部合同编号的组合视图。
    """

    order: Order
    plan: Plan
    trading_date: date
    external_order_id: str | None


@dataclass(frozen=True)
class FillRecordRow:
    """
    执行域存储联查的成交及上游计划/批次/原单记录，供业务层结合账本费用组装全局成交视图。
    """

    fill: BookedFill
    order: Order
    plan: Plan
    batch: Batch
    filled_at: datetime | None


@dataclass(frozen=True)
class PendingResourceRejection:
    """
    等待外层执行资源核对的终端拒单记录，绑定原单与对应固定计划。
    """

    order_id: str
    plan: Plan


@dataclass(frozen=True)
class SimulatedBaseline:
    """
    模拟委托提交生效时已见过的盘口基线，用于排除多笔委托并发时的提交前缓存复用。
    """

    bids: tuple[BookLevel, ...]
    asks: tuple[BookLevel, ...]
    sequence: int | None
    source_time: datetime | None


_SIM_BASELINE = TypeAdapter(SimulatedBaseline)


def install_execution_tables(conn: Connection) -> None:
    """
    在新工作台初始化事务内创建执行域全部持久化表与唯一身份索引。

    :param conn: 初始化事务内的底层 SQLite 连接；本函数不提交事务。
    """
    for sql in (
        "CREATE TABLE ex_batch(id TEXT PRIMARY KEY NOT NULL, body TEXT NOT NULL)",
        "CREATE TABLE ex_plan(id TEXT PRIMARY KEY NOT NULL, body TEXT NOT NULL)",
        "CREATE TABLE ex_order(id TEXT PRIMARY KEY NOT NULL, body TEXT NOT NULL)",
        "CREATE TABLE ex_fill(id TEXT PRIMARY KEY NOT NULL, body TEXT NOT NULL)",
        "CREATE TABLE ex_evidence(id TEXT PRIMARY KEY NOT NULL, body TEXT NOT NULL)",
        "CREATE TABLE ex_account(id INTEGER PRIMARY KEY CHECK(id=1), account_id TEXT NOT NULL)",
        "CREATE UNIQUE INDEX ex_one_batch ON ex_batch(json_extract(body,'$.run_id'))",
        "CREATE UNIQUE INDEX ex_one_order ON ex_order(json_extract(body,'$.plan_id'))",
        "CREATE TABLE ex_origin(id TEXT PRIMARY KEY REFERENCES ex_order(id), day TEXT NOT NULL, external_id TEXT, UNIQUE(day,external_id))",
        "CREATE TABLE ex_command(action TEXT, target TEXT, key TEXT, body TEXT NOT NULL, PRIMARY KEY(action,target,key))",
        "CREATE TABLE ex_manual_evidence(evidence_id TEXT PRIMARY KEY REFERENCES ex_evidence(id))",
        "CREATE TABLE ex_resource_rejection(order_id TEXT PRIMARY KEY REFERENCES ex_order(id), state TEXT NOT NULL)",
        "CREATE TABLE ex_decision(batch_id TEXT REFERENCES ex_batch(id), intent_id TEXT, reason TEXT NOT NULL, basis TEXT NOT NULL, PRIMARY KEY(batch_id,intent_id))",
        "CREATE TABLE ex_sim_consumption(unit_id TEXT NOT NULL, cycle_id TEXT NOT NULL, update_id TEXT NOT NULL, side TEXT NOT NULL, rank INTEGER NOT NULL, consumed_shares INTEGER NOT NULL, PRIMARY KEY(unit_id,cycle_id,update_id,side,rank))",
        "CREATE TABLE ex_sim_match(id TEXT PRIMARY KEY NOT NULL, order_id TEXT NOT NULL REFERENCES ex_order(id), body TEXT NOT NULL)",
        "CREATE INDEX ex_sim_match_order ON ex_sim_match(order_id)",
        "CREATE TABLE ex_sim_baseline(order_id TEXT PRIMARY KEY REFERENCES ex_order(id), body TEXT NOT NULL)",
    ):
        conn.execute(sql)


EXECUTION_SCHEMA = SchemaComponent(
    name="execution",
    tables=(
        "ex_batch",
        "ex_plan",
        "ex_order",
        "ex_fill",
        "ex_evidence",
        "ex_account",
        "ex_origin",
        "ex_command",
        "ex_manual_evidence",
        "ex_resource_rejection",
        "ex_decision",
        "ex_sim_consumption",
        "ex_sim_match",
        "ex_sim_baseline",
    ),
    indexes=("ex_one_batch", "ex_one_order", "ex_sim_match_order"),
    install=install_execution_tables,
    resource_triggers=(
        ResourceTrigger(
            "ex_order",
            "UPDATE",
            "COALESCE(json_extract(NEW.body,'$.environment'),'live')='live' "
            "AND json_extract(NEW.body,'$.termination') IN ('rejected','not_sent','filled','remainder_cancelled') "
            "AND NEW.body != OLD.body",
        ),
    ),
    change_rules=(
        ChangeRule("ex_batch", ("body",), ("runs",)),
        ChangeRule("ex_plan", ("body",), ("plans",)),
        ChangeRule("ex_order", ("body",), ("orders",)),
        ChangeRule("ex_fill", ("body",), ("orders",)),
        ChangeRule("ex_evidence", ("body",), ("orders",)),
        ChangeRule("ex_sim_match", ("body",), ("orders",)),
        ChangeRule("ex_account", ("account_id",), ("account",)),
    ),
)


def _decision_basis(decision: PlanningDecision) -> str:
    payload: dict[str, object] = {}
    if decision.blocking_plan_id is not None:
        payload["blocking_plan_id"] = decision.blocking_plan_id
    if decision.blocking_order_id is not None:
        payload["blocking_order_id"] = decision.blocking_order_id
    if decision.conflicting_intent_ids:
        payload["conflicting_intent_ids"] = list(decision.conflicting_intent_ids)
    if decision.conflicting_node_ids:
        payload["conflicting_node_ids"] = list(decision.conflicting_node_ids)
    if not payload:
        return "{}"
    return json.dumps(payload, ensure_ascii=False)


class ExecutionStore:
    """
    交易执行域类型化存储接口；只参与调用方传入的受限短事务，不自行开启或提交事务。
    """

    def save_batch(self, tx: WriteTx, batch: Batch) -> None:
        """
        按批次稳定身份保存交易批次。

        :param tx: 调用方活动写事务句柄。
        :param batch: 待持久化的交易批次。
        """
        _write_conn(tx).execute(
            "INSERT INTO ex_batch(id,body) VALUES (?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
            (batch.batch_id, _BATCH.dump_json(batch).decode()),
        )

    def find_batch(self, tx: ReadTx, batch_id: str) -> Batch | None:
        """
        按批次身份查询交易批次，不存在时返回 None。

        :param tx: 调用方活动只读或写事务句柄。
        :param batch_id: 交易批次稳定身份。
        :return: 匹配的交易批次，或 None。
        """
        row = _read_conn(tx).execute("SELECT body FROM ex_batch WHERE id=?", (batch_id,)).fetchone()
        return None if row is None else _BATCH.validate_json(row[0])

    def get_batch(self, tx: ReadTx, batch_id: str) -> Batch:
        """
        按批次身份读取交易批次，不存在时抛出 not_found 业务拒绝。

        :param tx: 调用方活动只读或写事务句柄。
        :param batch_id: 交易批次稳定身份。
        :return: 匹配的交易批次。
        :raises Rejected: 指定批次不存在时抛出 code="not_found"。
        """
        batch = self.find_batch(tx, batch_id)
        if batch is None:
            raise Rejected(Problem("not_found", _NOT_FOUND_MESSAGE))
        return batch

    def list_batches(self, tx: ReadTx, *, run_id: str | None = None) -> tuple[Batch, ...]:
        """
        按插入顺序列出交易批次，支持按工作流轮次身份过滤。

        :param tx: 调用方活动只读或写事务句柄。
        :param run_id: 可选轮次身份筛选条件。
        :return: 符合条件的交易批次元组。
        """
        if run_id is None:
            rows = _read_conn(tx).execute("SELECT body FROM ex_batch ORDER BY rowid")
        else:
            rows = _read_conn(tx).execute(
                "SELECT body FROM ex_batch WHERE json_extract(body,'$.run_id')=? ORDER BY rowid",
                (run_id,),
            )
        return tuple(_BATCH.validate_json(row[0]) for row in rows)

    def insert_decisions(self, tx: WriteTx, batch_id: str, decisions: Sequence[PlanningDecision]) -> None:
        """
        在批次规划事务内写入同批各交易意图的裁决记录。

        :param tx: 调用方活动写事务句柄。
        :param batch_id: 所属交易批次身份。
        :param decisions: 待记录的意图裁决序列。
        """
        if not decisions:
            return
        _write_conn(tx).executemany(
            "INSERT INTO ex_decision(batch_id,intent_id,reason,basis) VALUES (?,?,?,?)",
            ((batch_id, item.intent_id, item.reason, _decision_basis(item)) for item in decisions),
        )

    def list_batch_skips(self, tx: ReadTx, batch_id: str, *, exclude_reason: str) -> tuple[PlanningSkip, ...]:
        """
        按裁决写入顺序列出指定批次中未生成计划的跳过意图及阻挡身份。

        :param tx: 调用方活动只读或写事务句柄。
        :param batch_id: 交易批次身份。
        :param exclude_reason: 表示已生成计划的原因文案，查询时予以排除。
        :return: 跳过意图元组。
        """
        rows = _read_conn(tx).execute(
            "SELECT intent_id, reason, basis FROM ex_decision WHERE batch_id=? AND reason<>? ORDER BY rowid",
            (batch_id, exclude_reason),
        )
        result: list[PlanningSkip] = []
        for intent_id, reason, raw_basis in rows:
            basis = json.loads(raw_basis) if raw_basis else {}
            result.append(
                PlanningSkip(
                    intent_id=intent_id,
                    reason=reason,
                    blocking_plan_id=basis.get("blocking_plan_id"),
                    blocking_order_id=basis.get("blocking_order_id"),
                    conflicting_intent_ids=tuple(basis.get("conflicting_intent_ids") or ()),
                    conflicting_node_ids=tuple(basis.get("conflicting_node_ids") or ()),
                )
            )
        return tuple(result)

    def save_plan(self, tx: WriteTx, plan: Plan) -> None:
        """
        按稳定身份保存或更新固定计划。

        :param tx: 调用方活动写事务句柄。
        :param plan: 待持久化的固定计划。
        """
        _write_conn(tx).execute(
            "INSERT INTO ex_plan(id,body) VALUES (?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
            (plan.plan_id, _PLAN.dump_json(plan).decode()),
        )

    def find_plan(self, tx: ReadTx, plan_id: str) -> Plan | None:
        """
        按身份查询固定计划，不存在时返回 None。

        :param tx: 调用方活动只读或写事务句柄。
        :param plan_id: 固定计划身份。
        :return: 匹配的固定计划，或 None。
        """
        row = _read_conn(tx).execute("SELECT body FROM ex_plan WHERE id=?", (plan_id,)).fetchone()
        return None if row is None else _PLAN.validate_json(row[0])

    def get_plan(self, tx: ReadTx, plan_id: str) -> Plan:
        """
        按身份读取固定计划，不存在时抛出 not_found 业务拒绝。

        :param tx: 调用方活动只读或写事务句柄。
        :param plan_id: 固定计划身份。
        :return: 匹配的固定计划。
        :raises Rejected: 指定计划不存在时抛出 code="not_found"。
        """
        plan = self.find_plan(tx, plan_id)
        if plan is None:
            raise Rejected(Problem("not_found", _NOT_FOUND_MESSAGE))
        return plan

    def list_plans(
        self,
        tx: ReadTx,
        *,
        batch_id: str | None = None,
        unit_id: str | None = None,
        cycle_id: str | None = None,
        status: PlanStatus | None = None,
        reason: str | None = None,
        environment: TradingEnvironment | None = None,
    ) -> tuple[Plan, ...]:
        """
        按插入顺序查询固定计划，支持按批次、交易单元、模拟周期、状态、失效原因与交易环境组合过滤。

        :param tx: 调用方活动只读或写事务句柄。
        :param batch_id: 可选交易批次身份筛选。
        :param unit_id: 可选交易单元身份筛选。
        :param cycle_id: 可选模拟周期身份筛选。
        :param status: 可选计划状态筛选。
        :param reason: 可选计划原因文案筛选。
        :param environment: 可选交易环境筛选（live 或 simulated）。
        :return: 符合条件的固定计划元组。
        """
        clauses: list[str] = []
        args: list[str] = []
        if batch_id is not None:
            clauses.append("json_extract(body,'$.batch_id')=?")
            args.append(batch_id)
        if unit_id is not None:
            clauses.append("json_extract(body,'$.position.unit_id')=?")
            args.append(unit_id)
        if cycle_id is not None:
            clauses.append("json_extract(body,'$.cycle_id')=?")
            args.append(cycle_id)
        if status is not None:
            clauses.append("json_extract(body,'$.status')=?")
            args.append(status)
        if reason is not None:
            clauses.append("json_extract(body,'$.reason')=?")
            args.append(reason)
        if environment is not None:
            clauses.append("COALESCE(json_extract(body,'$.environment'),'live')=?")
            args.append(environment)
        where = " AND ".join(clauses) if clauses else "1"
        rows = _read_conn(tx).execute(f"SELECT body FROM ex_plan WHERE {where} ORDER BY rowid", args)
        return tuple(_PLAN.validate_json(row[0]) for row in rows)

    def list_plans_page(
        self,
        tx: ReadTx,
        *,
        batch_id: str | None = None,
        unit_id: str | None = None,
        cycle_id: str | None = None,
        status: PlanStatus | None = None,
        reason: str | None = None,
        environment: TradingEnvironment | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[tuple[Plan, ...], int]:
        """
        分页查询固定计划及匹配总数；非失效状态在 SQL 层直接分页，避免全表反序列化。
        """
        clauses: list[str] = []
        args: list[str | int] = []
        if batch_id is not None:
            clauses.append("json_extract(body,'$.batch_id')=?")
            args.append(batch_id)
        if unit_id is not None:
            clauses.append("json_extract(body,'$.position.unit_id')=?")
            args.append(unit_id)
        if cycle_id is not None:
            clauses.append("json_extract(body,'$.cycle_id')=?")
            args.append(cycle_id)
        if status is not None:
            clauses.append("json_extract(body,'$.status')=?")
            args.append(status)
        if reason is not None:
            clauses.append("json_extract(body,'$.reason')=?")
            args.append(reason)
        if environment is not None:
            clauses.append("COALESCE(json_extract(body,'$.environment'),'live')=?")
            args.append(environment)
        where = " AND ".join(clauses) if clauses else "1"
        conn = _read_conn(tx)
        total = int(conn.execute(f"SELECT COUNT(*) FROM ex_plan WHERE {where}", args).fetchone()[0])
        if total == 0 or offset >= total:
            return (), total
        if status == "invalid":
            rows = conn.execute(
                f"SELECT id, json_extract(body,'$.deadline') FROM ex_plan WHERE {where} ORDER BY rowid DESC",
                args,
            ).fetchall()
            rows.sort(key=lambda item: datetime.fromisoformat(str(item[1])), reverse=True)
            page_ids = tuple(str(pid) for pid, _ in rows[offset : offset + limit])
            if not page_ids:
                return (), total
            placeholders = ",".join("?" for _ in page_ids)
            body_by_id = {
                str(pid): _PLAN.validate_json(body)
                for pid, body in conn.execute(f"SELECT id, body FROM ex_plan WHERE id IN ({placeholders})", page_ids)
            }
            return tuple(body_by_id[pid] for pid in page_ids if pid in body_by_id), total
        rows = conn.execute(
            f"SELECT body FROM ex_plan WHERE {where} ORDER BY rowid LIMIT ? OFFSET ?",
            [*args, limit, offset],
        )
        return tuple(_PLAN.validate_json(row[0]) for row in rows), total

    def list_unsent_plans(self, tx: ReadTx) -> tuple[Plan, ...]:
        """
        查询全部尚未提交为原单的活跃计划（先 pending 后 authorized，同类内保持插入次序）。

        :param tx: 调用方活动只读或写事务句柄。
        :return: 活跃未发计划元组。
        """
        rows = _read_conn(tx).execute(
            "SELECT body FROM ex_plan "
            "WHERE json_extract(body,'$.status') IN ('pending','authorized') "
            "ORDER BY CASE json_extract(body,'$.status') WHEN 'pending' THEN 0 ELSE 1 END, rowid"
        )
        return tuple(_PLAN.validate_json(row[0]) for row in rows)

    def save_order(self, tx: WriteTx, order: Order) -> None:
        """
        按稳定身份保存或更新原单状态。

        :param tx: 调用方活动写事务句柄。
        :param order: 待持久化的原单。
        """
        _write_conn(tx).execute(
            "INSERT INTO ex_order(id,body) VALUES (?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
            (order.order_id, _ORDER.dump_json(order).decode()),
        )

    def find_order(self, tx: ReadTx, order_id: str) -> Order | None:
        """
        按身份查询原单，不存在时返回 None。

        :param tx: 调用方活动只读或写事务句柄。
        :param order_id: 原单稳定身份。
        :return: 匹配的原单，或 None。
        """
        row = _read_conn(tx).execute("SELECT body FROM ex_order WHERE id=?", (order_id,)).fetchone()
        return None if row is None else _ORDER.validate_json(row[0])

    def get_order(self, tx: ReadTx, order_id: str) -> Order:
        """
        按身份读取原单，不存在时抛出 not_found 业务拒绝。

        :param tx: 调用方活动只读或写事务句柄。
        :param order_id: 原单稳定身份。
        :return: 匹配的原单。
        :raises Rejected: 指定原单不存在时抛出 code="not_found"。
        """
        order = self.find_order(tx, order_id)
        if order is None:
            raise Rejected(Problem("not_found", _NOT_FOUND_MESSAGE))
        return order

    def find_order_by_plan(self, tx: ReadTx, plan_id: str) -> Order | None:
        """
        按固定计划身份查询已建立的唯一原单，不存在时返回 None。

        :param tx: 调用方活动只读或写事务句柄。
        :param plan_id: 固定计划身份。
        :return: 关联原单，或 None。
        """
        row = (
            _read_conn(tx)
            .execute("SELECT body FROM ex_order WHERE json_extract(body,'$.plan_id')=?", (plan_id,))
            .fetchone()
        )
        return None if row is None else _ORDER.validate_json(row[0])

    def list_orders(
        self,
        tx: ReadTx,
        *,
        plan_id: str | None = None,
        unit_id: str | None = None,
        cycle_id: str | None = None,
        reconciliation: ReconciliationStatus | None = None,
        send_state: SendState | None = None,
        environment: TradingEnvironment | None = None,
        open_only: bool = False,
        limit: int | None = None,
    ) -> tuple[Order, ...]:
        """
        按插入顺序查询原单，支持按计划、交易单元、模拟周期、核对状态、发送认知、交易环境、未完成筛选及条数上限过滤。

        :param tx: 调用方活动只读或写事务句柄。
        :param plan_id: 可选固定计划身份筛选。
        :param unit_id: 可选交易单元身份筛选。
        :param cycle_id: 可选模拟周期身份筛选。
        :param reconciliation: 可选核对状态筛选。
        :param send_state: 可选发送认知状态筛选。
        :param environment: 可选交易环境筛选。
        :param open_only: 为 True 时仅返回尚未核清终结（reconciliation <> 'reconciled'）的原单。
        :param limit: 可选最大返回条数；为空时不限制。
        :return: 符合条件的原单元组。
        """
        clauses: list[str] = []
        args: list[str | int] = []
        if plan_id is not None:
            clauses.append("json_extract(o.body,'$.plan_id')=?")
            args.append(plan_id)
        if reconciliation is not None:
            clauses.append("json_extract(o.body,'$.reconciliation')=?")
            args.append(reconciliation)
        if open_only:
            clauses.append("json_extract(o.body,'$.reconciliation')<>'reconciled'")
        if send_state is not None:
            clauses.append("json_extract(o.body,'$.send_state')=?")
            args.append(send_state)
        if environment is not None:
            clauses.append("COALESCE(json_extract(o.body,'$.environment'),'live')=?")
            args.append(environment)
        join = ""
        if unit_id is not None or cycle_id is not None:
            join = " JOIN ex_plan p ON p.id=json_extract(o.body,'$.plan_id')"
            if unit_id is not None:
                clauses.append("json_extract(p.body,'$.position.unit_id')=?")
                args.append(unit_id)
            if cycle_id is not None:
                clauses.append("json_extract(p.body,'$.cycle_id')=?")
                args.append(cycle_id)
        where = " AND ".join(clauses) if clauses else "1"
        limit_sql = ""
        if limit is not None:
            limit_sql = " LIMIT ?"
            args.append(limit)
        rows = _read_conn(tx).execute(
            f"SELECT o.body FROM ex_order o{join} WHERE {where} ORDER BY o.rowid{limit_sql}", args
        )
        return tuple(_ORDER.validate_json(row[0]) for row in rows)

    def list_orders_page(
        self,
        tx: ReadTx,
        *,
        plan_id: str | None = None,
        unit_id: str | None = None,
        cycle_id: str | None = None,
        reconciliation: ReconciliationStatus | None = None,
        send_state: SendState | None = None,
        environment: TradingEnvironment | None = None,
        open_only: bool = False,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[tuple[Order, ...], int]:
        """
        在 SQL 层按过滤条件计数并分页读取原单，避免全表反序列化。
        """
        clauses: list[str] = []
        args: list[str | int] = []
        if plan_id is not None:
            clauses.append("json_extract(o.body,'$.plan_id')=?")
            args.append(plan_id)
        if reconciliation is not None:
            clauses.append("json_extract(o.body,'$.reconciliation')=?")
            args.append(reconciliation)
        if open_only:
            clauses.append("json_extract(o.body,'$.reconciliation')<>'reconciled'")
        if send_state is not None:
            clauses.append("json_extract(o.body,'$.send_state')=?")
            args.append(send_state)
        if environment is not None:
            clauses.append("COALESCE(json_extract(o.body,'$.environment'),'live')=?")
            args.append(environment)
        join = ""
        if unit_id is not None or cycle_id is not None:
            join = " JOIN ex_plan p ON p.id=json_extract(o.body,'$.plan_id')"
            if unit_id is not None:
                clauses.append("json_extract(p.body,'$.position.unit_id')=?")
                args.append(unit_id)
            if cycle_id is not None:
                clauses.append("json_extract(p.body,'$.cycle_id')=?")
                args.append(cycle_id)
        where = " AND ".join(clauses) if clauses else "1"
        conn = _read_conn(tx)
        total = int(conn.execute(f"SELECT COUNT(*) FROM ex_order o{join} WHERE {where}", args).fetchone()[0])
        if total == 0 or offset >= total:
            return (), total
        rows = conn.execute(
            f"SELECT o.body FROM ex_order o{join} WHERE {where} ORDER BY o.rowid LIMIT ? OFFSET ?",
            [*args, limit, offset],
        )
        return tuple(_ORDER.validate_json(row[0]) for row in rows), total

    def list_open_orders(
        self,
        tx: ReadTx,
        *,
        unit_ids: tuple[str, ...] = (),
        workflow_id: str | None = None,
        side: Side | None = None,
        active_cycles: Mapping[str, str | None] | None = None,
    ) -> tuple[OpenOrderSnapshot, ...]:
        """
        联查未终结原单及其固定计划、来源工作流与提交时刻，按单元、工作流范围、方向和当前活动模拟周期过滤。

        :param tx: 调用方活动只读或写事务句柄。
        :param unit_ids: 可选交易单元过滤；为空表示全部单元。
        :param workflow_id: 可选来源工作流过滤；为空表示不限工作流。
        :param side: 可选买卖方向过滤；为空表示双向全部。
        :param active_cycles: 可选各单元当前活动模拟周期映射；提供时仅保留实盘及匹配当前活动周期的模拟委托。
        :return: 按原单插入顺序排列的 OpenOrderSnapshot 元组。
        """
        conn = _read_conn(tx)
        raw_rows = conn.execute(
            "SELECT o.body, p.body, b.body "
            "FROM ex_order o "
            "JOIN ex_plan p ON p.id=json_extract(o.body,'$.plan_id') "
            "JOIN ex_batch b ON b.id=json_extract(p.body,'$.batch_id') "
            "WHERE json_extract(o.body,'$.reconciliation')<>'reconciled' "
            "ORDER BY o.rowid"
        ).fetchall()
        if not raw_rows:
            return ()
        scoped_units = set(unit_ids) if unit_ids else None
        matched: list[tuple[Order, Plan, Batch]] = []
        for ob, pb, bb in raw_rows:
            order = _ORDER.validate_json(ob)
            plan = _PLAN.validate_json(pb)
            batch = _BATCH.validate_json(bb)
            uid = plan.position.unit_id
            if scoped_units is not None and uid not in scoped_units:
                continue
            if workflow_id is not None and batch.workflow_id != workflow_id:
                continue
            if side is not None and plan.side != side:
                continue
            if (
                active_cycles is not None
                and order.environment == "simulated"
                and uid in active_cycles
                and plan.cycle_id != active_cycles[uid]
            ):
                continue
            matched.append((order, plan, batch))
        if not matched:
            return ()
        live_ids = tuple(dict.fromkeys(o.order_id for o, _, _ in matched if o.environment == "live"))
        live_submitted: dict[str, datetime] = {}
        if live_ids:
            placeholders = ",".join("?" for _ in live_ids)
            for (raw_ev,) in conn.execute(
                f"SELECT body FROM ex_evidence WHERE json_extract(body,'$.order_id') IN ({placeholders}) ORDER BY rowid",
                live_ids,
            ):
                ev = _EVIDENCE.validate_json(raw_ev)
                live_submitted.setdefault(ev.order_id, ev.observed_at)
        snapshots: list[OpenOrderSnapshot] = []
        for order, plan, batch in matched:
            if order.environment == "simulated":
                submitted_at = order.effective_at or plan.generated_at
            else:
                submitted_at = live_submitted.get(order.order_id, plan.generated_at)
            remaining = max(0, plan.shares - order.filled_shares)
            if order.cancel_state == "requested":
                status = "cancel_requested"
            elif order.cancel_state == "unknown":
                status = "cancel_unknown"
            elif (
                order.send_state == "possibly_sent"
                or order.termination == "unknown"
                or order.reconciliation == "needs_evidence"
            ):
                status = "unknown"
            elif order.filled_shares > 0:
                status = "partial_filled"
            else:
                status = "open"
            snapshots.append(
                OpenOrderSnapshot(
                    order_id=order.order_id,
                    plan_id=plan.plan_id,
                    workflow_id=batch.workflow_id,
                    source_node_id=plan.main_node_id,
                    unit_id=plan.position.unit_id,
                    environment=order.environment,
                    cycle_id=plan.cycle_id,
                    security=plan.position.security,
                    side=plan.side,
                    order_price=plan.limit_price,
                    order_shares=plan.shares,
                    filled_shares=order.filled_shares,
                    remaining_shares=remaining,
                    submitted_at=submitted_at,
                    status=status,
                    reconciliation=order.reconciliation,
                    termination=order.termination,
                    cancel_state=order.cancel_state,
                )
            )
        return tuple(snapshots)

    def list_unreconciled_orders(
        self, tx: ReadTx, *, environment: TradingEnvironment | None = None
    ) -> tuple[Order, ...]:
        """
        按插入顺序查询全部尚未核清的原单（tracking 或 needs_evidence），可按交易环境筛选。

        :param tx: 调用方活动只读或写事务句柄。
        :param environment: 可选交易环境筛选；为空时返回全部环境。
        :return: 未核清原单元组。
        """
        if environment is None:
            rows = _read_conn(tx).execute(
                "SELECT body FROM ex_order WHERE json_extract(body,'$.reconciliation')<>'reconciled' ORDER BY rowid"
            )
        else:
            rows = _read_conn(tx).execute(
                "SELECT body FROM ex_order WHERE json_extract(body,'$.reconciliation')<>'reconciled' "
                "AND COALESCE(json_extract(body,'$.environment'),'live')=? ORDER BY rowid",
                (environment,),
            )
        return tuple(_ORDER.validate_json(row[0]) for row in rows)

    def order_summary(
        self,
        tx: ReadTx,
        *,
        refreshed_at: datetime,
        environment: TradingEnvironment | None = None,
        unit_id: str | None = None,
        cycle_id: str | None = None,
    ) -> OrderSummary:
        """
        统计当前事务快照内各核对状态与发送结果未知的原单数量摘要，支持按交易环境、交易单元与模拟周期过滤。

        :param tx: 调用方活动只读或写事务句柄。
        :param refreshed_at: 统计时间戳。
        :param environment: 可选交易环境筛选。
        :param unit_id: 可选交易单元筛选。
        :param cycle_id: 可选模拟周期筛选。
        :return: 原单汇总计数。
        """
        clauses: list[str] = []
        args: list[str] = []
        join = ""
        if environment is not None:
            clauses.append("COALESCE(json_extract(o.body,'$.environment'),'live')=?")
            args.append(environment)
        if unit_id is not None or cycle_id is not None:
            join = " JOIN ex_plan p ON p.id=json_extract(o.body,'$.plan_id')"
            if unit_id is not None:
                clauses.append("json_extract(p.body,'$.position.unit_id')=?")
                args.append(unit_id)
            if cycle_id is not None:
                clauses.append("json_extract(p.body,'$.cycle_id')=?")
                args.append(cycle_id)
        where = " AND ".join(clauses) if clauses else "1"
        row = (
            _read_conn(tx)
            .execute(
                "SELECT "
                "COUNT(*), "
                "COALESCE(SUM(CASE WHEN json_extract(o.body,'$.reconciliation')='tracking' THEN 1 ELSE 0 END), 0), "
                "COALESCE(SUM(CASE WHEN json_extract(o.body,'$.reconciliation')='needs_evidence' THEN 1 ELSE 0 END), 0), "
                "COALESCE(SUM(CASE WHEN json_extract(o.body,'$.reconciliation')='reconciled' THEN 1 ELSE 0 END), 0), "
                "COALESCE(SUM(CASE WHEN json_extract(o.body,'$.reconciliation')='tracking' "
                "AND json_extract(o.body,'$.send_state')='possibly_sent' THEN 1 ELSE 0 END), 0) "
                f"FROM ex_order o{join} WHERE {where}",
                args,
            )
            .fetchone()
        )
        total, tracking, needs_evidence, reconciled, possibly_sent = row if row is not None else (0, 0, 0, 0, 0)
        return OrderSummary(
            total=int(total),
            tracking=int(tracking),
            needs_evidence=int(needs_evidence),
            reconciled=int(reconciled),
            possibly_sent=int(possibly_sent),
            refreshed_at=refreshed_at,
        )

    def insert_origin(self, tx: WriteTx, order_id: str, trading_date: date) -> None:
        """
        在原单提交同一事务内登记原委托北京交易日。

        :param tx: 调用方活动写事务句柄。
        :param order_id: 新建原单身份。
        :param trading_date: 原单建立时的北京交易日。
        """
        _write_conn(tx).execute(
            "INSERT INTO ex_origin(id,day) VALUES (?,?)",
            (order_id, trading_date.isoformat()),
        )

    def bind_origin_external_id(self, tx: WriteTx, order_id: str, external_order_id: str) -> None:
        """
        为原单绑定券商外部合同编号；同日同外部编号已绑定他单时抛出 invalid 业务拒绝。

        :param tx: 调用方活动写事务句柄。
        :param order_id: 本地原单身份。
        :param external_order_id: 券商外部合同编号。
        :raises Rejected: 同日外部合同编号已绑定到另一张本地原单时抛出 code="invalid"。
        """
        try:
            _write_conn(tx).execute(
                "UPDATE ex_origin SET external_id=? WHERE id=?",
                (external_order_id, order_id),
            )
        except IntegrityError as exc:
            raise Rejected(Problem("invalid", "外部原单已绑定到另一张本地原单")) from exc

    def get_order_origin(self, tx: ReadTx, order_id: str) -> OrderOrigin:
        """
        读取指定原单及其关联固定计划、原委托交易日与外部编号。

        :param tx: 调用方活动只读或写事务句柄。
        :param order_id: 本地原单身份。
        :return: 原单来源组合记录。
        :raises Rejected: 指定原单不存在时抛出 code="not_found"。
        """
        row = (
            _read_conn(tx)
            .execute(
                "SELECT o.body, p.body, g.day, g.external_id "
                "FROM ex_order o "
                "JOIN ex_plan p ON p.id=json_extract(o.body,'$.plan_id') "
                "JOIN ex_origin g ON g.id=o.id "
                "WHERE o.id=?",
                (order_id,),
            )
            .fetchone()
        )
        if row is None:
            raise Rejected(Problem("not_found", _NOT_FOUND_MESSAGE))
        return OrderOrigin(
            order=_ORDER.validate_json(row[0]),
            plan=_PLAN.validate_json(row[1]),
            trading_date=date.fromisoformat(row[2]),
            external_order_id=row[3],
        )

    def list_bound_origins(self, tx: ReadTx) -> tuple[BoundOrigin, ...]:
        """
        列出全部已绑定外部合同编号的实盘原单来源及对应固定计划，供终端证据关联。

        :param tx: 调用方活动只读或写事务句柄。
        :return: 已绑定原单来源元组。
        """
        rows = _read_conn(tx).execute(
            "SELECT g.day, g.external_id, g.id, p.body "
            "FROM ex_origin g "
            "JOIN ex_order o ON o.id=g.id "
            "JOIN ex_plan p ON p.id=json_extract(o.body,'$.plan_id') "
            "WHERE g.external_id IS NOT NULL "
            "AND COALESCE(json_extract(o.body,'$.environment'),'live')='live' "
            "ORDER BY g.rowid"
        )
        return tuple(
            BoundOrigin(
                trading_date=date.fromisoformat(day),
                external_order_id=external_id,
                order_id=order_id,
                plan=_PLAN.validate_json(plan_body),
            )
            for day, external_id, order_id, plan_body in rows
        )

    def list_order_origins(
        self, tx: ReadTx, *, environment: TradingEnvironment | None = None
    ) -> tuple[OrderOrigin, ...]:
        """
        按插入顺序列出原单及其对应固定计划与原委托交易日，可按交易环境筛选。

        :param tx: 调用方活动只读或写事务句柄。
        :param environment: 可选交易环境筛选；为空时返回全部环境。
        :return: 原单来源组合记录元组。
        """
        if environment is None:
            rows = _read_conn(tx).execute(
                "SELECT o.body, p.body, g.day, g.external_id "
                "FROM ex_order o "
                "JOIN ex_plan p ON p.id=json_extract(o.body,'$.plan_id') "
                "JOIN ex_origin g ON g.id=o.id "
                "ORDER BY o.rowid"
            )
        else:
            rows = _read_conn(tx).execute(
                "SELECT o.body, p.body, g.day, g.external_id "
                "FROM ex_order o "
                "JOIN ex_plan p ON p.id=json_extract(o.body,'$.plan_id') "
                "JOIN ex_origin g ON g.id=o.id "
                "WHERE COALESCE(json_extract(o.body,'$.environment'),'live')=? "
                "ORDER BY o.rowid",
                (environment,),
            )
        return tuple(
            OrderOrigin(
                order=_ORDER.validate_json(order_body),
                plan=_PLAN.validate_json(plan_body),
                trading_date=date.fromisoformat(day),
                external_order_id=external_id,
            )
            for order_body, plan_body, day, external_id in rows
        )

    def get_bound_account_id(self, tx: ReadTx) -> str | None:
        """
        读取本库已核验绑定的终端账户身份，尚未建立绑定时返回 None。

        :param tx: 调用方活动只读或写事务句柄。
        :return: 已绑定的终端账户身份，或 None。
        """
        return _bound_account_id(_read_conn(tx))

    def bind_account_id(self, tx: WriteTx, account_id: str) -> str:
        """
        若本库尚未绑定终端账户则写入该身份，并返回本库实际绑定的账户身份。

        :param tx: 调用方活动写事务句柄。
        :param account_id: 期望建立绑定的终端账户身份。
        :return: 持久化后的实际绑定账户身份；若与传入值不同说明本库已绑定其他账户。
        """
        conn = _write_conn(tx)
        conn.execute(
            "INSERT OR IGNORE INTO ex_account(id,account_id) VALUES (?,?)",
            (_BOUND_ACCOUNT_ROW_ID, account_id),
        )
        bound = _bound_account_id(conn)
        assert bound is not None
        return bound

    def save_fill(self, tx: WriteTx, fill: BookedFill) -> None:
        """
        按稳定本地成交身份保存已入账成交明细。

        :param tx: 调用方活动写事务句柄。
        :param fill: 待持久化的已入账成交记录。
        """
        _write_conn(tx).execute(
            "INSERT INTO ex_fill(id,body) VALUES (?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
            (fill.fill_id, _FILL.dump_json(fill).decode()),
        )

    def find_fill(self, tx: ReadTx, fill_id: str) -> BookedFill | None:
        """
        按稳定本地成交身份查找已入账成交，不存在时返回 None。

        :param tx: 调用方活动只读或写事务句柄。
        :param fill_id: 本地复合唯一成交身份。
        :return: 匹配的已入账成交，或 None。
        """
        row = _read_conn(tx).execute("SELECT body FROM ex_fill WHERE id=?", (fill_id,)).fetchone()
        return None if row is None else _FILL.validate_json(row[0])

    def list_fills(self, tx: ReadTx, *, order_id: str | None = None) -> tuple[BookedFill, ...]:
        """
        按插入顺序列出已入账成交，支持按本地原单身份过滤。

        :param tx: 调用方活动只读或写事务句柄。
        :param order_id: 可选本地原单身份筛选。
        :return: 符合条件的已入账成交元组。
        """
        if order_id is None:
            rows = _read_conn(tx).execute("SELECT body FROM ex_fill ORDER BY rowid")
        else:
            rows = _read_conn(tx).execute(
                "SELECT body FROM ex_fill WHERE json_extract(body,'$.order_id')=? ORDER BY rowid",
                (order_id,),
            )
        return tuple(_FILL.validate_json(row[0]) for row in rows)

    def list_fill_records(
        self,
        tx: ReadTx,
        *,
        environment: TradingEnvironment | None = None,
        unit_id: str | None = None,
        order_id: str | None = None,
        cycle_id: str | None = None,
    ) -> tuple[FillRecordRow, ...]:
        """
        按成交入账倒序联查已入账成交及其原单、计划、批次与成交时刻，支持按环境、单元、原单与模拟周期过滤。

        :param tx: 调用方活动只读或写事务句柄。
        :param environment: 可选交易环境筛选。
        :param unit_id: 可选交易单元筛选。
        :param order_id: 可选原单身份筛选。
        :param cycle_id: 可选模拟周期身份筛选。
        :return: 符合条件的成交联查记录元组（最新入账在前）。
        """
        clauses: list[str] = []
        args: list[str] = []
        if environment is not None:
            clauses.append("COALESCE(json_extract(o.body,'$.environment'),'live')=?")
            args.append(environment)
        if unit_id is not None:
            clauses.append("json_extract(p.body,'$.position.unit_id')=?")
            args.append(unit_id)
        if order_id is not None:
            clauses.append("o.id=?")
            args.append(order_id)
        if cycle_id is not None:
            clauses.append("json_extract(p.body,'$.cycle_id')=?")
            args.append(cycle_id)
        where = " AND ".join(clauses) if clauses else "1"
        conn = _read_conn(tx)
        raw_rows = conn.execute(
            "SELECT f.body, o.body, p.body, b.body "
            "FROM ex_fill f "
            "JOIN ex_order o ON o.id=json_extract(f.body,'$.order_id') "
            "JOIN ex_plan p ON p.id=json_extract(o.body,'$.plan_id') "
            "JOIN ex_batch b ON b.id=json_extract(p.body,'$.batch_id') "
            f"WHERE {where} "
            "ORDER BY f.rowid DESC",
            args,
        ).fetchall()
        if not raw_rows:
            return ()
        decoded = [
            (_FILL.validate_json(fb), _ORDER.validate_json(ob), _PLAN.validate_json(pb), _BATCH.validate_json(bb))
            for fb, ob, pb, bb in raw_rows
        ]
        sim_order_ids = tuple(dict.fromkeys(o.order_id for _, o, _, _ in decoded if o.environment == "simulated"))
        live_order_ids = tuple(dict.fromkeys(o.order_id for _, o, _, _ in decoded if o.environment == "live"))

        sim_times: dict[str, datetime] = {}
        if sim_order_ids:
            placeholders = ",".join("?" for _ in sim_order_ids)
            for (raw_match,) in conn.execute(
                f"SELECT body FROM ex_sim_match WHERE order_id IN ({placeholders}) ORDER BY rowid",
                sim_order_ids,
            ):
                match = _SIM_MATCH.validate_json(raw_match)
                for level in match.levels:
                    sim_times.setdefault(level.fill_id, match.observed_at)
                if match.mode in ("open_auction", "close_auction") and match.filled_shares > 0 and match.update_id:
                    auction_fid = uuid5(
                        NAMESPACE_URL, json.dumps(["sim_fill", match.order_id, match.update_id, "auction"])
                    ).hex
                    sim_times.setdefault(auction_fid, match.observed_at)

        live_times: dict[tuple[str, str, str], datetime] = {}
        if live_order_ids:
            placeholders = ",".join("?" for _ in live_order_ids)
            for (raw_ev,) in conn.execute(
                f"SELECT body FROM ex_evidence WHERE json_extract(body,'$.order_id') IN ({placeholders}) "
                "ORDER BY rowid",
                live_order_ids,
            ):
                ev = _EVIDENCE.validate_json(raw_ev)
                for item in ev.fills:
                    live_times.setdefault(
                        (ev.order_id, item.trading_date.isoformat(), item.fill_id), item.occurred_at or ev.observed_at
                    )

        results: list[FillRecordRow] = []
        for fill, order, plan, batch in decoded:
            if order.environment == "simulated":
                filled_at = sim_times.get(fill.fill_id)
            else:
                filled_at = fill.occurred_at or live_times.get(
                    (order.order_id, fill.trading_date.isoformat(), fill.broker_fill_id)
                )
            results.append(FillRecordRow(fill=fill, order=order, plan=plan, batch=batch, filled_at=filled_at))
        return tuple(results)

    def list_fill_records_page(
        self,
        tx: ReadTx,
        *,
        environment: TradingEnvironment | None = None,
        unit_id: str | None = None,
        order_id: str | None = None,
        cycle_id: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[tuple[FillRecordRow, ...], int]:
        """
        在 SQL 层按入账倒序计数并分页联查已入账成交，仅对当前页加载撮合依据与实盘证据时间。
        """
        clauses: list[str] = []
        args: list[str | int] = []
        if environment is not None:
            clauses.append("COALESCE(json_extract(o.body,'$.environment'),'live')=?")
            args.append(environment)
        if unit_id is not None:
            clauses.append("json_extract(p.body,'$.position.unit_id')=?")
            args.append(unit_id)
        if order_id is not None:
            clauses.append("o.id=?")
            args.append(order_id)
        if cycle_id is not None:
            clauses.append("json_extract(p.body,'$.cycle_id')=?")
            args.append(cycle_id)
        where = " AND ".join(clauses) if clauses else "1"
        conn = _read_conn(tx)
        join_sql = (
            "FROM ex_fill f "
            "JOIN ex_order o ON o.id=json_extract(f.body,'$.order_id') "
            "JOIN ex_plan p ON p.id=json_extract(o.body,'$.plan_id') "
            "JOIN ex_batch b ON b.id=json_extract(p.body,'$.batch_id') "
        )
        total = int(conn.execute(f"SELECT COUNT(*) {join_sql}WHERE {where}", args).fetchone()[0])
        if total == 0 or offset >= total:
            return (), total
        raw_rows = conn.execute(
            f"SELECT f.body, o.body, p.body, b.body {join_sql}WHERE {where} ORDER BY f.rowid DESC LIMIT ? OFFSET ?",
            [*args, limit, offset],
        ).fetchall()
        decoded = [
            (_FILL.validate_json(fb), _ORDER.validate_json(ob), _PLAN.validate_json(pb), _BATCH.validate_json(bb))
            for fb, ob, pb, bb in raw_rows
        ]
        sim_order_ids = tuple(dict.fromkeys(o.order_id for _, o, _, _ in decoded if o.environment == "simulated"))
        live_order_ids = tuple(dict.fromkeys(o.order_id for _, o, _, _ in decoded if o.environment == "live"))
        sim_times, live_times = self.list_fill_timestamps(
            tx, sim_order_ids=sim_order_ids, live_order_ids=live_order_ids
        )
        results: list[FillRecordRow] = []
        for fill, order, plan, batch in decoded:
            if order.environment == "simulated":
                filled_at = sim_times.get(fill.fill_id)
            else:
                filled_at = fill.occurred_at or live_times.get(
                    (order.order_id, fill.trading_date.isoformat(), fill.broker_fill_id)
                )
            results.append(FillRecordRow(fill=fill, order=order, plan=plan, batch=batch, filled_at=filled_at))
        return tuple(results), total

    def list_batch_workflows(self, tx: ReadTx, batch_ids: Sequence[str] = ()) -> dict[str, str]:
        """
        轻量读取交易批次对应的来源工作流身份映射，不反序列化批次意图列表。
        """
        conn = _read_conn(tx)
        if not batch_ids:
            rows = conn.execute("SELECT id, json_extract(body,'$.workflow_id') FROM ex_batch")
        else:
            unique = tuple(dict.fromkeys(batch_ids))
            placeholders = ",".join("?" for _ in unique)
            rows = conn.execute(
                f"SELECT id, json_extract(body,'$.workflow_id') FROM ex_batch WHERE id IN ({placeholders})",
                unique,
            )
        return {str(bid): str(wid) for bid, wid in rows if wid}

    def list_fill_timestamps(
        self,
        tx: ReadTx,
        *,
        sim_order_ids: Sequence[str] = (),
        live_order_ids: Sequence[str] = (),
    ) -> tuple[dict[str, datetime], dict[tuple[str, str, str], datetime]]:
        """
        轻量解析模拟撮合与实盘证据中的成交发生时刻，用于分时段统计与成交列表时间戳补齐。
        """
        conn = _read_conn(tx)
        sim_times: dict[str, datetime] = {}
        if sim_order_ids:
            unique_sim = tuple(dict.fromkeys(sim_order_ids))
            placeholders = ",".join("?" for _ in unique_sim)
            for (raw_match,) in conn.execute(
                f"SELECT body FROM ex_sim_match WHERE order_id IN ({placeholders}) ORDER BY rowid",
                unique_sim,
            ):
                match = json.loads(raw_match)
                observed = datetime.fromisoformat(str(match["observed_at"]))
                for level in match.get("levels") or ():
                    fid = level.get("fill_id")
                    if fid:
                        sim_times.setdefault(str(fid), observed)
                if (
                    match.get("mode") in ("open_auction", "close_auction")
                    and int(match.get("filled_shares") or 0) > 0
                    and match.get("update_id")
                ):
                    auction_fid = uuid5(
                        NAMESPACE_URL,
                        json.dumps(["sim_fill", str(match["order_id"]), str(match["update_id"]), "auction"]),
                    ).hex
                    sim_times.setdefault(auction_fid, observed)

        live_times: dict[tuple[str, str, str], datetime] = {}
        if live_order_ids:
            unique_live = tuple(dict.fromkeys(live_order_ids))
            placeholders = ",".join("?" for _ in unique_live)
            for (raw_ev,) in conn.execute(
                f"SELECT body FROM ex_evidence WHERE json_extract(body,'$.order_id') IN ({placeholders}) "
                "ORDER BY rowid",
                unique_live,
            ):
                ev = json.loads(raw_ev)
                oid = str(ev["order_id"])
                observed = datetime.fromisoformat(str(ev["observed_at"]))
                for item in ev.get("fills") or ():
                    occurred_raw = item.get("occurred_at")
                    ts = datetime.fromisoformat(str(occurred_raw)) if occurred_raw else observed
                    live_times.setdefault((oid, str(item["trading_date"]), str(item["fill_id"])), ts)
        return sim_times, live_times

    def list_execution_funnel_raw(
        self,
        tx: ReadTx,
        *,
        unit_ids: tuple[str, ...],
        workflow_id: str | None = None,
        active_cycles: Mapping[str, str | None] | None = None,
        cycle_started_by_unit: Mapping[str, datetime] | None = None,
        cutoff_date: date | None = None,
        target_date: date | None = None,
        planned_reason: str = "已规划",
    ) -> ExecutionFunnelRaw:
        """
        轻量单次扫描筛选范围内的交易批次、跳过裁决、固定计划与原单进度，供总览执行转化漏斗与滑点统计使用。
        """
        if not unit_ids:
            return ExecutionFunnelRaw(0, 0, (), ())
        conn = _read_conn(tx)
        unit_set = set(unit_ids)
        cycles = active_cycles or {}
        cycle_starts = cycle_started_by_unit or {}

        plan_args: list[str] = list(unit_ids)
        unit_placeholders = ",".join("?" for _ in unit_ids)
        wf_clause = ""
        if workflow_id is not None:
            wf_clause = " AND json_extract(b.body,'$.workflow_id')=?"
            plan_args.append(workflow_id)
        raw_plan_rows = conn.execute(
            "SELECT p.id, p.body, b.id, json_extract(b.body,'$.workflow_id'), o.id, o.body "
            "FROM ex_plan p "
            "JOIN ex_batch b ON b.id=json_extract(p.body,'$.batch_id') "
            "LEFT JOIN ex_order o ON json_extract(o.body,'$.plan_id')=p.id "
            f"WHERE json_extract(p.body,'$.position.unit_id') IN ({unit_placeholders}){wf_clause} "
            "ORDER BY p.rowid",
            plan_args,
        ).fetchall()

        plan_rows: list[FunnelPlanRow] = []
        plan_batch_dates: dict[str, date] = {}
        for pid, raw_plan, bid, wid, oid, raw_order in raw_plan_rows:
            plan_data = json.loads(raw_plan)
            uid = str(plan_data["position"]["unit_id"])
            cid_raw = plan_data.get("cycle_id")
            cid = str(cid_raw) if cid_raw is not None else None
            if uid in cycles and cycles[uid] is not None and cid != cycles[uid]:
                continue
            gen_at = datetime.fromisoformat(str(plan_data["generated_at"]))
            gen_day = gen_at.astimezone(BEIJING).date()
            plan_batch_dates.setdefault(str(bid), gen_day)
            if cutoff_date is not None and gen_day < cutoff_date:
                continue
            if target_date is not None and gen_day != target_date:
                continue
            rule_data = plan_data.get("rule") or {}
            conf_raw = rule_data.get("confirmation", "manual")
            confirmation: Literal["manual", "auto"] = "auto" if conf_raw == "auto" else "manual"
            order_data = json.loads(raw_order) if raw_order else None
            plan_rows.append(
                FunnelPlanRow(
                    plan_id=str(pid),
                    batch_id=str(bid),
                    workflow_id=str(wid or ""),
                    unit_id=uid,
                    cycle_id=cid,
                    side=plan_data["side"],
                    status=plan_data["status"],
                    reason=plan_data.get("reason"),
                    replaced_by_plan_id=plan_data.get("replaced_by_plan_id"),
                    confirmation=confirmation,
                    limit_price=Decimal(str(plan_data["limit_price"])),
                    shares=int(plan_data["shares"]),
                    generated_at=gen_at,
                    order_id=str(oid) if oid is not None else None,
                    order_termination=str(order_data["termination"]) if order_data else None,
                    order_reconciliation=str(order_data["reconciliation"]) if order_data else None,
                    order_filled_shares=int(order_data.get("filled_shares") or 0) if order_data else 0,
                    order_filled_amount=Decimal(str(order_data.get("filled_amount") or "0"))
                    if order_data
                    else Decimal(0),
                )
            )

        batch_args: list[str] = []
        batch_where = ""
        if workflow_id is not None:
            batch_where = " WHERE json_extract(body,'$.workflow_id')=?"
            batch_args.append(workflow_id)
        decision_by_key: dict[tuple[str, str], str] = {
            (str(bid), str(iid)): str(reason)
            for bid, iid, reason in conn.execute("SELECT batch_id, intent_id, reason FROM ex_decision")
        }
        intent_count = 0
        skipped_count = 0
        skip_reasons: Counter[str] = Counter()
        for bid, raw_batch in conn.execute(f"SELECT id, body FROM ex_batch{batch_where} ORDER BY rowid", batch_args):
            batch_data = json.loads(raw_batch)
            intents = batch_data.get("intents") or ()
            if not intents:
                continue
            bid_str = str(bid)
            for intent in intents:
                uid = str(intent["position"]["unit_id"])
                if uid not in unit_set:
                    continue
                deadline_at = datetime.fromisoformat(str(intent["deadline"]))
                cycle_start = cycle_starts.get(uid)
                if cycle_start is not None and deadline_at < cycle_start:
                    continue
                intent_day = plan_batch_dates.get(bid_str) or deadline_at.astimezone(BEIJING).date()
                if cutoff_date is not None and intent_day < cutoff_date:
                    continue
                if target_date is not None and intent_day != target_date:
                    continue
                intent_count += 1
                reason = decision_by_key.get((bid_str, str(intent["intent_id"])))
                if reason is not None and reason != planned_reason:
                    skipped_count += 1
                    skip_reasons[reason] += 1

        return ExecutionFunnelRaw(
            intent_count=intent_count,
            skipped_intent_count=skipped_count,
            skip_reason_counts=tuple(skip_reasons.most_common(8)),
            plans=tuple(plan_rows),
        )

    def save_evidence(self, tx: WriteTx, evidence: OrderEvidence) -> None:
        """
        按稳定证据身份保存或刷新原单证据。

        :param tx: 调用方活动写事务句柄。
        :param evidence: 待持久化的原单证据。
        """
        _write_conn(tx).execute(
            "INSERT INTO ex_evidence(id,body) VALUES (?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
            (evidence.evidence_id, _EVIDENCE.dump_json(evidence).decode()),
        )

    def find_evidence(self, tx: ReadTx, evidence_id: str) -> OrderEvidence | None:
        """
        按稳定证据身份查找原单证据，不存在时返回 None。

        :param tx: 调用方活动只读或写事务句柄。
        :param evidence_id: 原单证据稳定身份。
        :return: 匹配的原单证据，或 None。
        """
        row = _read_conn(tx).execute("SELECT body FROM ex_evidence WHERE id=?", (evidence_id,)).fetchone()
        return None if row is None else _EVIDENCE.validate_json(row[0])

    def list_evidence(self, tx: ReadTx, *, order_id: str | None = None) -> tuple[OrderEvidence, ...]:
        """
        按插入顺序列出原单证据，支持按本地原单身份过滤。

        :param tx: 调用方活动只读或写事务句柄。
        :param order_id: 可选本地原单身份筛选。
        :return: 符合条件的原单证据元组。
        """
        if order_id is None:
            rows = _read_conn(tx).execute("SELECT body FROM ex_evidence ORDER BY rowid")
        else:
            rows = _read_conn(tx).execute(
                "SELECT body FROM ex_evidence WHERE json_extract(body,'$.order_id')=? ORDER BY rowid",
                (order_id,),
            )
        return tuple(_EVIDENCE.validate_json(row[0]) for row in rows)

    def mark_manual_evidence(self, tx: WriteTx, evidence_id: str) -> None:
        """
        标记指定原单证据来自带幂等键的人工补录，后续自动观察不得覆写其观察时点。

        :param tx: 调用方活动写事务句柄。
        :param evidence_id: 已持久化的人工补录证据身份。
        """
        _write_conn(tx).execute("INSERT OR IGNORE INTO ex_manual_evidence(evidence_id) VALUES (?)", (evidence_id,))

    def is_manual_evidence(self, tx: ReadTx, evidence_id: str) -> bool:
        """
        判断指定原单证据是否曾作为人工补录记录保护。

        :param tx: 调用方活动只读或写事务句柄。
        :param evidence_id: 原单证据身份。
        :return: 若为人工补录证据返回 True，否则返回 False。
        """
        row = _read_conn(tx).execute("SELECT 1 FROM ex_manual_evidence WHERE evidence_id=?", (evidence_id,)).fetchone()
        return row is not None

    def find_evidence_command(self, tx: ReadTx, order_id: str, key: str) -> OrderEvidence | None:
        """
        按原单身份与请求幂等键查找已记录的补录证据正文，不存在时返回 None。

        :param tx: 调用方活动只读或写事务句柄。
        :param order_id: 本地原单身份。
        :param key: 客户端提交的补录请求幂等键。
        :return: 首次提交时保存的原单证据，或 None。
        """
        row = (
            _read_conn(tx)
            .execute(
                "SELECT body FROM ex_command WHERE action='evidence' AND target=? AND key=?",
                (order_id, key),
            )
            .fetchone()
        )
        return None if row is None else _EVIDENCE.validate_json(row[0])

    def record_evidence_command(self, tx: WriteTx, order_id: str, key: str, evidence: OrderEvidence) -> None:
        """
        登记原单补录命令的请求幂等键与证据正文，供重放校验。

        :param tx: 调用方活动写事务句柄。
        :param order_id: 本地原单身份。
        :param key: 补录请求幂等键。
        :param evidence: 本次提交的原单证据。
        """
        _write_conn(tx).execute(
            "INSERT INTO ex_command(action,target,key,body) VALUES ('evidence',?,?,?)",
            (order_id, key, _EVIDENCE.dump_json(evidence).decode()),
        )

    def try_record_query_command(self, tx: WriteTx, order_id: str, key: str) -> bool:
        """
        尝试登记一次原单手动查询命令键；若同键已登记返回 False 供调用方幂等重放。

        :param tx: 调用方活动写事务句柄。
        :param order_id: 本地原单身份。
        :param key: 查询请求幂等键。
        :return: 首次登记返回 True，重复键返回 False。
        """
        cursor = _write_conn(tx).execute(
            "INSERT OR IGNORE INTO ex_command(action,target,key,body) VALUES ('query',?,?, '')",
            (order_id, key),
        )
        return cursor.rowcount > 0

    def delete_query_command(self, tx: WriteTx, order_id: str, key: str) -> None:
        """
        在手动查询未保存新证据时清除查询命令键，允许客户端沿用原键重试。

        :param tx: 调用方活动写事务句柄。
        :param order_id: 本地原单身份。
        :param key: 查询请求幂等键。
        """
        _write_conn(tx).execute(
            "DELETE FROM ex_command WHERE action='query' AND target=? AND key=?",
            (order_id, key),
        )

    def complete_query_command(self, tx: WriteTx, order_id: str, key: str, evidence_id: str) -> None:
        """
        在提交终端观察的事务中登记查询结果身份，包括与既有记录合并的观察。
        """
        _write_conn(tx).execute(
            "UPDATE ex_command SET body=? WHERE action='query' AND target=? AND key=?",
            (evidence_id, order_id, key),
        )

    def query_result_identity(self, tx: ReadTx, order_id: str, key: str) -> str | None:
        """
        读取已提交的查询结果身份；未完成或旧命令未记录结果身份时返回 None。
        """
        row = (
            _read_conn(tx)
            .execute("SELECT body FROM ex_command WHERE action='query' AND target=? AND key=?", (order_id, key))
            .fetchone()
        )
        return row[0] or None if row is not None else None

    def has_cancel_command(self, tx: ReadTx, order_id: str, key: str) -> bool:
        """
        检查指定撤单幂等键是否已登记。

        :param tx: 调用方活动只读或写事务句柄。
        :param order_id: 本地原单身份。
        :param key: 撤单请求幂等键。
        :return: 已登记返回 True，否则返回 False。
        """
        row = (
            _read_conn(tx)
            .execute(
                "SELECT 1 FROM ex_command WHERE action='cancel' AND target=? AND key=?",
                (order_id, key),
            )
            .fetchone()
        )
        return row is not None

    def record_cancel_command(self, tx: WriteTx, order_id: str, key: str) -> None:
        """
        登记一次撤单请求幂等键，防止同键重复触发终端撤单。

        :param tx: 调用方活动写事务句柄。
        :param order_id: 本地原单身份。
        :param key: 撤单请求幂等键。
        """
        _write_conn(tx).execute(
            "INSERT INTO ex_command(action,target,key,body) VALUES ('cancel',?,?, '')",
            (order_id, key),
        )

    def prune_commands(self, tx: WriteTx, today: date, *, exclude_order_id: str | None = None) -> None:
        """
        清理早于当日且已核清原单的历史命令收据，保留当日及未核清原单记录以支持原身份重试。

        :param tx: 调用方活动写事务句柄。
        :param today: 当前北京交易日，早于该日期且已核清的原单收据会被清理。
        :param exclude_order_id: 可选排除的当前原单身份，避免清理本次事务刚写入的收据。
        """
        conn = _write_conn(tx)
        if exclude_order_id is None:
            conn.execute(
                "DELETE FROM ex_command WHERE target IN ("
                "SELECT o.id FROM ex_order o JOIN ex_origin g ON g.id=o.id "
                "WHERE json_extract(o.body,'$.reconciliation')='reconciled' AND g.day<?)",
                (today.isoformat(),),
            )
            return
        conn.execute(
            "DELETE FROM ex_command WHERE target<>? AND target IN ("
            "SELECT o.id FROM ex_order o JOIN ex_origin g ON g.id=o.id "
            "WHERE json_extract(o.body,'$.reconciliation')='reconciled' AND g.day<?)",
            (exclude_order_id, today.isoformat()),
        )

    def record_resource_rejection(self, tx: WriteTx, order_id: str) -> bool:
        """
        登记一笔因终端资金或持仓不足拒单而产生的待核对记录；已存在时保持原状。

        :param tx: 调用方活动写事务句柄。
        :param order_id: 被拒本地原单身份。
        :return: 首次登记返回 True，重复登记返回 False。
        """
        cursor = _write_conn(tx).execute(
            "INSERT OR IGNORE INTO ex_resource_rejection(order_id,state) VALUES (?, 'pending')",
            (order_id,),
        )
        return cursor.rowcount > 0

    def claim_resource_rejection(self, tx: WriteTx, order_id: str) -> bool:
        """
        将处于 pending 状态的资源拒单认领为 checking，防止并发重复核对同一拒单。

        :param tx: 调用方活动写事务句柄。
        :param order_id: 被拒本地原单身份。
        :return: 成功认领返回 True，已被认领或核对完成返回 False。
        """
        cursor = _write_conn(tx).execute(
            "UPDATE ex_resource_rejection SET state='checking' WHERE order_id=? AND state='pending'",
            (order_id,),
        )
        return cursor.rowcount > 0

    def update_resource_rejection_state(self, tx: WriteTx, order_id: str, state: ResourceRejectionState) -> None:
        """
        更新资源拒单记录的核对状态（pending、checking 或 checked）。

        :param tx: 调用方活动写事务句柄。
        :param order_id: 被拒本地原单身份。
        :param state: 目标状态。
        """
        _write_conn(tx).execute(
            "UPDATE ex_resource_rejection SET state=? WHERE order_id=?",
            (state, order_id),
        )

    def reset_checking_resource_rejections(self, tx: WriteTx) -> None:
        """
        重启恢复时将上次进程中断遗留的 checking 状态重置为 pending，以便重新补查。

        :param tx: 调用方活动写事务句柄。
        """
        _write_conn(tx).execute("UPDATE ex_resource_rejection SET state='pending' WHERE state='checking'")

    def list_pending_resource_rejections(self, tx: ReadTx) -> tuple[PendingResourceRejection, ...]:
        """
        按登记顺序列出全部待核对的资源拒单及其对应固定计划。

        :param tx: 调用方活动只读或写事务句柄。
        :return: 待核对资源拒单元组。
        """
        rows = _read_conn(tx).execute(
            "SELECT r.order_id, p.body "
            "FROM ex_resource_rejection r "
            "JOIN ex_order o ON o.id=r.order_id "
            "JOIN ex_plan p ON p.id=json_extract(o.body,'$.plan_id') "
            "WHERE r.state='pending' "
            "ORDER BY r.rowid"
        )
        return tuple(PendingResourceRejection(order_id, _PLAN.validate_json(plan_body)) for order_id, plan_body in rows)

    def has_pending_resource_rejection(self, tx: ReadTx) -> bool:
        """
        判断是否存在尚未核对完成的资源拒单记录。

        :param tx: 调用方活动只读或写事务句柄。
        :return: 存在待核对记录返回 True，否则返回 False。
        """
        row = _read_conn(tx).execute("SELECT 1 FROM ex_resource_rejection WHERE state='pending' LIMIT 1").fetchone()
        return row is not None

    def list_open_simulated_origins(
        self,
        tx: ReadTx,
        *,
        security: Security | None = None,
        trading_date: date | None = None,
    ) -> tuple[OrderOrigin, ...]:
        """
        按插入顺序列出当前仍处于开放跟踪状态的模拟原单及其计划与交易日，支持按证券与交易日过滤。

        :param tx: 调用方活动只读或写事务句柄。
        :param security: 可选证券身份筛选。
        :param trading_date: 可选原委托北京交易日筛选。
        :return: 符合条件的开放模拟原单来源记录元组。
        """
        clauses = [
            "COALESCE(json_extract(o.body,'$.environment'),'live')='simulated'",
            "json_extract(o.body,'$.reconciliation')<>'reconciled'",
            "json_extract(o.body,'$.termination')='open'",
        ]
        args: list[str] = []
        if security is not None:
            clauses.append("json_extract(p.body,'$.position.security.market')=?")
            clauses.append("json_extract(p.body,'$.position.security.code')=?")
            args.extend((security.market, security.code))
        if trading_date is not None:
            clauses.append("g.day=?")
            args.append(trading_date.isoformat())
        rows = _read_conn(tx).execute(
            "SELECT o.body, p.body, g.day, g.external_id "
            "FROM ex_order o "
            "JOIN ex_plan p ON p.id=json_extract(o.body,'$.plan_id') "
            "JOIN ex_origin g ON g.id=o.id "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY o.rowid",
            args,
        )
        return tuple(
            OrderOrigin(
                order=_ORDER.validate_json(order_body),
                plan=_PLAN.validate_json(plan_body),
                trading_date=date.fromisoformat(day),
                external_order_id=external_id,
            )
            for order_body, plan_body, day, external_id in rows
        )

    def save_sim_baseline(self, tx: WriteTx, order_id: str, baseline: SimulatedBaseline) -> None:
        """
        保存模拟原单提交生效时的盘口基线，避免并发委托复用提交前缓存。

        :param tx: 调用方活动写事务句柄。
        :param order_id: 模拟原单身份。
        :param baseline: 提交时采集到的盘口基线。
        """
        _write_conn(tx).execute(
            "INSERT INTO ex_sim_baseline(order_id,body) VALUES (?,?) "
            "ON CONFLICT(order_id) DO UPDATE SET body=excluded.body",
            (order_id, _SIM_BASELINE.dump_json(baseline).decode()),
        )

    def clear_sim_baseline(self, tx: WriteTx, order_id: str) -> None:
        """
        首次确认新有效盘口后移除该单提交基线，此后由行情游标识别连续重复盘口。
        """
        _write_conn(tx).execute("DELETE FROM ex_sim_baseline WHERE order_id=?", (order_id,))

    def find_sim_baseline(self, tx: ReadTx, order_id: str) -> SimulatedBaseline | None:
        """
        读取模拟原单提交生效时的盘口基线，不存在时返回 None。

        :param tx: 调用方活动只读或写事务句柄。
        :param order_id: 模拟原单身份。
        :return: 盘口基线，或 None。
        """
        row = _read_conn(tx).execute("SELECT body FROM ex_sim_baseline WHERE order_id=?", (order_id,)).fetchone()
        return None if row is None else _SIM_BASELINE.validate_json(row[0])

    def get_sim_consumption(
        self,
        tx: ReadTx,
        unit_id: str,
        cycle_id: str,
        update_id: str,
        side: SimBookSide,
        rank: int,
    ) -> int:
        """
        查询指定虚拟单元及模拟周期在某次市场行情更新指定盘口档位上已消耗的股数。

        :param tx: 调用方活动只读或写事务句柄。
        :param unit_id: 虚拟交易单元身份。
        :param cycle_id: 所属模拟周期身份。
        :param update_id: 市场行情更新稳定身份。
        :param side: 盘口方向（ask、bid 或 auction）。
        :param rank: 档位序号（连续竞价 1 至 5，集合竞价为 0）。
        :return: 已消耗股数，尚无记录时返回 0。
        """
        row = (
            _read_conn(tx)
            .execute(
                "SELECT consumed_shares FROM ex_sim_consumption "
                "WHERE unit_id=? AND cycle_id=? AND update_id=? AND side=? AND rank=?",
                (unit_id, cycle_id, update_id, side, rank),
            )
            .fetchone()
        )
        return int(row[0]) if row is not None else 0

    def add_sim_consumption(
        self,
        tx: WriteTx,
        unit_id: str,
        cycle_id: str,
        update_id: str,
        side: SimBookSide,
        rank: int,
        shares: int,
    ) -> int:
        """
        在同一事务内累加指定虚拟单元及模拟周期在某次行情更新档位上的消耗股数。

        :param tx: 调用方活动写事务句柄。
        :param unit_id: 虚拟交易单元身份。
        :param cycle_id: 所属模拟周期身份。
        :param update_id: 市场行情更新稳定身份。
        :param side: 盘口方向（ask、bid 或 auction）。
        :param rank: 档位序号（连续竞价 1 至 5，集合竞价为 0）。
        :param shares: 本次新增消耗股数。
        :return: 累加后的总消耗股数。
        """
        conn = _write_conn(tx)
        conn.execute(
            "INSERT INTO ex_sim_consumption(unit_id,cycle_id,update_id,side,rank,consumed_shares) "
            "VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(unit_id,cycle_id,update_id,side,rank) "
            "DO UPDATE SET consumed_shares=consumed_shares+excluded.consumed_shares",
            (unit_id, cycle_id, update_id, side, rank, shares),
        )
        row = conn.execute(
            "SELECT consumed_shares FROM ex_sim_consumption "
            "WHERE unit_id=? AND cycle_id=? AND update_id=? AND side=? AND rank=?",
            (unit_id, cycle_id, update_id, side, rank),
        ).fetchone()
        return int(row[0])

    def save_sim_match(self, tx: WriteTx, match: SimulatedMatch) -> None:
        """
        按稳定身份保存或刷新模拟撮合依据记录。

        :param tx: 调用方活动写事务句柄。
        :param match: 待持久化的模拟撮合依据记录。
        """
        _write_conn(tx).execute(
            "INSERT INTO ex_sim_match(id,order_id,body) VALUES (?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET body=excluded.body",
            (match.match_id, match.order_id, _SIM_MATCH.dump_json(match).decode()),
        )

    def find_sim_match(self, tx: ReadTx, match_id: str) -> SimulatedMatch | None:
        """
        按稳定身份查询模拟撮合依据记录，不存在时返回 None。

        :param tx: 调用方活动只读或写事务句柄。
        :param match_id: 撮合依据稳定身份。
        :return: 匹配的撮合依据记录，或 None。
        """
        row = _read_conn(tx).execute("SELECT body FROM ex_sim_match WHERE id=?", (match_id,)).fetchone()
        return None if row is None else _SIM_MATCH.validate_json(row[0])

    def list_sim_matches(self, tx: ReadTx, *, order_id: str) -> tuple[SimulatedMatch, ...]:
        """
        按插入顺序列出指定模拟原单的全部撮合依据记录。

        :param tx: 调用方活动只读或写事务句柄。
        :param order_id: 模拟原单身份。
        :return: 模拟撮合依据元组。
        """
        rows = _read_conn(tx).execute(
            "SELECT body FROM ex_sim_match WHERE order_id=? ORDER BY rowid",
            (order_id,),
        )
        return tuple(_SIM_MATCH.validate_json(row[0]) for row in rows)
