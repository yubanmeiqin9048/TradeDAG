"""
工作流、修订、触发入口、调度记录、轮次、节点结果与成员的集中存储定义及类型化访问接口。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from sqlite3 import Connection
from typing import Any, Literal

from pydantic import ValidationError

from contracts.common import BEIJING, PositionKey, Problem, Rejected, Security, Subject
from contracts.ledger import TradingEnvironment
from contracts.runtime import ReadTx, WriteTx
from contracts.workflows import (
    ConditionHistoryRecord,
    EntryEvent,
    EntryEventStatus,
    Graph,
    Member,
    NodeResult,
    PortResult,
    Revision,
    Run,
    ScheduleSkip,
    TriggerNode,
    Workflow,
    WorkflowDraft,
    WorkflowDraftState,
    is_event_schedule,
)

from ._codec import canonical_json as _dump
from ._codec import load_json as _load
from .change_tracking import ChangeRule
from .schema import SchemaComponent
from .tx import _read_conn, _write_conn

type MemberKind = Literal["delivered", "skipped"]


@dataclass(frozen=True)
class PortMemberBatch:
    """
    单次节点发布中某个输出端口及类别对应的一批待持久化成员。
    """

    port_id: str
    kind: MemberKind
    members: tuple[Member, ...]


@dataclass(frozen=True)
class RunMemberEntry:
    """
    轮次内单个成员在指定节点与出口上的持久化记录，用于无重算路径追溯回放。
    """

    node_id: str
    result_id: str
    port_id: str
    kind: MemberKind
    member: Member


_WORKFLOW_SUMMARY_DATA = (
    "json_set(w.data, "
    "'$.paused', json(CASE WHEN "
    "json_extract(w.data, '$.archived')=1 OR NOT EXISTS "
    "(SELECT 1 FROM wf_entries e WHERE e.workflow=w.id AND e.paused=0) "
    "THEN 'true' ELSE 'false' END), "
    "'$.run_state', CASE "
    "WHEN json_extract(w.data, '$.archived')=1 OR NOT EXISTS "
    "(SELECT 1 FROM wf_entries e WHERE e.workflow=w.id AND e.paused=0) THEN 'paused' "
    "WHEN NOT EXISTS (SELECT 1 FROM wf_entries e WHERE e.workflow=w.id AND e.paused=1) THEN 'running' "
    "ELSE 'partial' END, "
    "'$.running_entries', CASE WHEN json_extract(w.data, '$.archived')=1 THEN 0 ELSE "
    "(SELECT COUNT(*) FROM wf_entries e WHERE e.workflow=w.id AND e.paused=0) END, "
    "'$.live_authorized', json(CASE WHEN "
    "EXISTS (SELECT 1 FROM wf_entries e WHERE e.workflow=w.id) AND NOT EXISTS "
    "(SELECT 1 FROM wf_entries e WHERE e.workflow=w.id AND e.live_authorized=0) "
    "THEN 'true' ELSE 'false' END), "
    "'$.simulated_authorized', json(CASE WHEN "
    "EXISTS (SELECT 1 FROM wf_entries e WHERE e.workflow=w.id) AND NOT EXISTS "
    "(SELECT 1 FROM wf_entries e WHERE e.workflow=w.id AND e.simulated_authorized=0) "
    "THEN 'true' ELSE 'false' END), "
    "'$.entry_count', (SELECT COUNT(*) FROM wf_entries e WHERE e.workflow=w.id), "
    "'$.live_authorized_entries', (SELECT COUNT(*) FROM wf_entries e WHERE e.workflow=w.id AND e.live_authorized=1), "
    "'$.simulated_authorized_entries', (SELECT COUNT(*) FROM wf_entries e WHERE e.workflow=w.id AND e.simulated_authorized=1), "
    "'$.has_draft', json(CASE WHEN EXISTS (SELECT 1 FROM wf_drafts d WHERE d.workflow=w.id AND d.has_draft=1) THEN 'true' ELSE 'false' END))"
)


@dataclass(frozen=True)
class EntryRecord:
    """
    工作流中单个触发入口的持久化控制状态与配置。
    """

    entry_id: str
    name: str
    paused: bool
    live_authorized: bool
    simulated_authorized: bool
    config: TriggerNode


@dataclass(frozen=True)
class SchedulableEntry:
    """
    当前可参与自动调度检查的触发入口及其所属工作流控制状态。
    """

    workflow: Workflow
    entry_id: str
    live_authorized: bool
    simulated_authorized: bool
    config: TriggerNode


@dataclass(frozen=True)
class EventEntryRecord:
    """
    非归档工作流中的事件触发入口及其控制状态，用于股票池与委托事件匹配。
    """

    workflow: Workflow
    entry_id: str
    paused: bool
    live_authorized: bool
    simulated_authorized: bool
    config: TriggerNode


@dataclass(frozen=True)
class SubmissionGateState:
    """
    发送前许可复查所需的入口暂停、按环境入口授权及本轮按环境许可状态。
    """

    entry_paused: bool
    entry_live_authorized: bool
    entry_simulated_authorized: bool
    run_live_permitted: bool
    run_simulated_permitted: bool


def install_workflows_tables(conn: Connection) -> None:
    """
    在新工作台初始化事务内创建工作流、修订、入口、调度记录、轮次、节点结果、出口结果与成员表及索引。

    :param conn: 初始化事务内的底层 SQLite 连接；本函数不提交事务。
    """
    for sql in (
        "CREATE TABLE wf_workflows (id TEXT PRIMARY KEY, revision TEXT NOT NULL, data TEXT NOT NULL)",
        "CREATE TABLE wf_revisions (id TEXT PRIMARY KEY, workflow TEXT NOT NULL REFERENCES wf_workflows(id), data TEXT NOT NULL)",
        "CREATE TABLE wf_drafts (workflow TEXT PRIMARY KEY REFERENCES wf_workflows(id), base_revision TEXT NOT NULL, draft_version INTEGER NOT NULL, has_draft INTEGER NOT NULL, updated_at TEXT NOT NULL, data TEXT NOT NULL)",
        "CREATE TABLE wf_entries (workflow TEXT REFERENCES wf_workflows(id), entry TEXT, name TEXT NOT NULL, paused INTEGER NOT NULL, live_authorized INTEGER NOT NULL, simulated_authorized INTEGER NOT NULL, config TEXT NOT NULL, PRIMARY KEY(workflow,entry))",
        "CREATE TABLE wf_schedule_checks (workflow TEXT NOT NULL REFERENCES wf_workflows(id), entry TEXT NOT NULL, scheduled TEXT NOT NULL, skipped INTEGER NOT NULL, data TEXT NOT NULL, PRIMARY KEY(workflow,entry,scheduled))",
        "CREATE INDEX wf_skips ON wf_schedule_checks(workflow,entry,scheduled DESC) WHERE skipped=1",
        "CREATE TABLE wf_runs (id TEXT PRIMARY KEY, workflow TEXT NOT NULL REFERENCES wf_workflows(id), revision TEXT NOT NULL REFERENCES wf_revisions(id), entry TEXT NOT NULL, trigger TEXT NOT NULL, active INTEGER NOT NULL, live_permitted INTEGER NOT NULL, simulated_permitted INTEGER NOT NULL, data TEXT NOT NULL, details_pruned INTEGER NOT NULL DEFAULT 0)",
        "CREATE UNIQUE INDEX wf_trigger_once ON wf_runs(workflow,entry,trigger)",
        "CREATE UNIQUE INDEX wf_one_active ON wf_runs(workflow,entry) WHERE active=1",
        "CREATE TABLE wf_results (id TEXT PRIMARY KEY, run TEXT NOT NULL REFERENCES wf_runs(id), node TEXT NOT NULL, data TEXT NOT NULL, UNIQUE(run,node))",
        "CREATE TABLE wf_port_results (result TEXT NOT NULL REFERENCES wf_results(id), run TEXT NOT NULL REFERENCES wf_runs(id), node TEXT NOT NULL, port TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(result,port), UNIQUE(run,node,port))",
        "CREATE TABLE wf_members (result TEXT NOT NULL REFERENCES wf_results(id), port TEXT NOT NULL, kind TEXT NOT NULL, ordinal INTEGER NOT NULL, data TEXT NOT NULL, PRIMARY KEY(result,port,kind,ordinal))",
        "CREATE TABLE wf_condition_history (workflow TEXT NOT NULL REFERENCES wf_workflows(id), node TEXT NOT NULL, port TEXT NOT NULL, fingerprint TEXT NOT NULL, unit_id TEXT NOT NULL, market TEXT NOT NULL, code TEXT NOT NULL, trading_date TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(workflow,node,port,fingerprint,unit_id,market,code,trading_date))",
        "CREATE TABLE wf_event_queue (event_id TEXT NOT NULL, workflow TEXT NOT NULL REFERENCES wf_workflows(id), entry TEXT NOT NULL, status TEXT NOT NULL, chain_id TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT, data TEXT NOT NULL, PRIMARY KEY(workflow,entry,event_id))",
        "CREATE INDEX wf_event_queue_status ON wf_event_queue(status,created_at)",
    ):
        conn.execute(sql)


WORKFLOWS_SCHEMA = SchemaComponent(
    name="workflows",
    tables=(
        "wf_workflows",
        "wf_revisions",
        "wf_drafts",
        "wf_entries",
        "wf_schedule_checks",
        "wf_runs",
        "wf_results",
        "wf_port_results",
        "wf_members",
        "wf_condition_history",
        "wf_event_queue",
    ),
    indexes=("wf_skips", "wf_trigger_once", "wf_one_active", "wf_event_queue_status"),
    install=install_workflows_tables,
    change_rules=(
        ChangeRule("wf_workflows", ("revision", "data"), ("workflows",)),
        ChangeRule("wf_revisions", ("workflow", "data"), ("workflows",)),
        ChangeRule("wf_drafts", ("base_revision", "draft_version", "has_draft", "updated_at", "data"), ("workflows",)),
        ChangeRule(
            "wf_entries", ("name", "paused", "live_authorized", "simulated_authorized", "config"), ("workflows",)
        ),
        ChangeRule("wf_runs", ("data",), ("runs",)),
        ChangeRule("wf_results", ("data",), ("runs",)),
        ChangeRule("wf_port_results", ("data",), ("runs",)),
        ChangeRule("wf_schedule_checks", ("data",), ("runs",)),
        ChangeRule("wf_event_queue", ("status", "data"), ("runs",)),
    ),
)


class WorkflowStore:
    """
    工作流业务的类型化存储接口；仅通过受限短事务句柄访问，不向外暴露表名、SQL 或底层连接。
    """

    def get_workflow(self, tx: ReadTx, workflow_id: str) -> Workflow | None:
        """
        读取工作流原始控制状态（不含入口授权汇总）。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param workflow_id: 工作流标识。
        :return: 找到时返回工作流对象，不存在时返回 None。
        """
        row = _read_conn(tx).execute("SELECT data FROM wf_workflows WHERE id=?", (workflow_id,)).fetchone()
        return _load(Workflow, row[0]) if row is not None else None

    def get_workflow_summary(self, tx: ReadTx, workflow_id: str) -> Workflow | None:
        """
        读取工作流对外汇总状态；`authorized` 汇总为至少有一个入口且全部入口均允许提交。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param workflow_id: 工作流标识。
        :return: 找到时返回汇总后的工作流对象，不存在时返回 None。
        """
        row = (
            _read_conn(tx)
            .execute(f"SELECT {_WORKFLOW_SUMMARY_DATA} FROM wf_workflows w WHERE w.id=?", (workflow_id,))
            .fetchone()
        )
        return _load(Workflow, row[0]) if row is not None else None

    def list_workflow_summaries_slice(self, tx: ReadTx, *, offset: int = 0, limit: int = 50) -> tuple[Workflow, ...]:
        """
        按创建顺序读取工作流汇总列表切片，用于页面聚合的共享只读快照。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param offset: 偏移条数。
        :param limit: 返回条数上限。
        :return: 汇总后的工作流元组。
        """
        rows = _read_conn(tx).execute(
            f"SELECT {_WORKFLOW_SUMMARY_DATA} FROM wf_workflows w ORDER BY w.rowid LIMIT ? OFFSET ?",
            (limit, offset),
        )
        return tuple(_load(Workflow, row[0]) for row in rows)

    def list_workflow_summaries(
        self, tx: ReadTx, *, offset: int = 0, limit: int = 50
    ) -> tuple[tuple[Workflow, ...], int]:
        """
        按创建顺序分页读取工作流汇总列表及总数（包含已归档工作流）。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param offset: 偏移条数。
        :param limit: 返回条数上限。
        :return: `(当前页工作流元组, 总数)`。
        """
        total = int(_read_conn(tx).execute("SELECT count(*) FROM wf_workflows").fetchone()[0])
        return self.list_workflow_summaries_slice(tx, offset=offset, limit=limit), total

    def list_all_workflows(self, tx: ReadTx) -> tuple[Workflow, ...]:
        """
        读取全部工作流的原始控制状态，供重启恢复时逐图处理。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :return: 工作流对象元组。
        """
        rows = _read_conn(tx).execute("SELECT data FROM wf_workflows ORDER BY rowid").fetchall()
        return tuple(_load(Workflow, row[0]) for row in rows)

    def list_all_workflow_summaries(self, tx: ReadTx) -> tuple[Workflow, ...]:
        """
        读取全部工作流的入口汇总状态，用于统计活跃与运行中工作流数。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :return: 汇总后的工作流对象元组。
        """
        rows = (
            _read_conn(tx).execute(f"SELECT {_WORKFLOW_SUMMARY_DATA} FROM wf_workflows w ORDER BY w.rowid").fetchall()
        )
        return tuple(_load(Workflow, row[0]) for row in rows)

    def count_active_and_running_workflows(self, tx: ReadTx) -> tuple[int, int]:
        """
        以单次 SQL 聚合统计未归档工作流数与至少含一个运行中入口的工作流数，避免全表反序列化。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :return: `(未归档工作流数, 运行中工作流数)`。
        """
        row = (
            _read_conn(tx)
            .execute(
                "SELECT COUNT(*), "
                "COALESCE(SUM(CASE WHEN EXISTS("
                "SELECT 1 FROM wf_entries e WHERE e.workflow=w.id AND e.paused=0"
                ") THEN 1 ELSE 0 END), 0) "
                "FROM wf_workflows w WHERE json_extract(w.data,'$.archived')=0"
            )
            .fetchone()
        )
        if row is None:
            return 0, 0
        return int(row[0]), int(row[1])

    def list_workflow_catalog(self, tx: ReadTx) -> tuple[tuple[str, str, bool], ...]:
        """
        轻量读取全部工作流的 `(workflow_id, name, archived)` 目录，不计算入口聚合子查询。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :return: 按创建顺序排列的 `(workflow_id, name, archived)` 元组。
        """
        rows = _read_conn(tx).execute(
            "SELECT id, json_extract(data,'$.name'), json_extract(data,'$.archived') FROM wf_workflows ORDER BY rowid"
        )
        return tuple((str(wid), str(name or wid), bool(archived)) for wid, name, archived in rows)

    def list_workflow_node_names(self, tx: ReadTx) -> dict[tuple[str, str], str]:
        """
        读取全部工作流当前修订中各节点的展示名称映射 `(workflow_id, node_id) -> node_name`。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :return: 节点展示名称映射。
        """
        rows = _read_conn(tx).execute("SELECT w.id, r.data FROM wf_workflows w JOIN wf_revisions r ON w.revision=r.id")
        names: dict[tuple[str, str], str] = {}
        for wid, raw_rev in rows:
            rev = json.loads(raw_rev)
            graph = rev.get("graph") or {}
            for node in graph.get("nodes") or ():
                nid = str(node.get("node_id") or "")
                label = str(node.get("name") or nid)
                if nid:
                    names[(str(wid), nid)] = label
        return names

    def count_runs_on_date(self, tx: ReadTx, *, trading_date: date, status: str) -> int:
        """
        统计指定北京时间交易日及状态的轮次总数；先用前后一日窗口在 SQL 层收窄范围，再按北京时间精确核对日期。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param trading_date: 目标北京时间日期。
        :param status: 目标轮次状态（如 failed、timed_out）。
        :return: 匹配轮次总数。
        """
        lo = (trading_date - timedelta(days=1)).isoformat()
        hi = (trading_date + timedelta(days=1)).isoformat()
        rows = _read_conn(tx).execute(
            "SELECT json_extract(data,'$.started_at') FROM wf_runs "
            "WHERE json_extract(data,'$.status')=? "
            "AND substr(json_extract(data,'$.started_at'),1,10) BETWEEN ? AND ?",
            (status, lo, hi),
        )
        count = 0
        for (raw_started,) in rows:
            if raw_started and datetime.fromisoformat(str(raw_started)).astimezone(BEIJING).date() == trading_date:
                count += 1
        return count

    def insert_workflow(self, tx: WriteTx, workflow: Workflow) -> None:
        """
        写入新建的工作流主记录。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param workflow: 待持久化的工作流控制状态。
        """
        _write_conn(tx).execute(
            "INSERT INTO wf_workflows VALUES (?,?,?)",
            (workflow.workflow_id, workflow.revision_id, _dump(workflow)),
        )

    def update_workflow(self, tx: WriteTx, workflow: Workflow) -> None:
        """
        更新工作流的当前修订标识与控制状态；未变更字段不会触发虚假变更通知。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param workflow: 更新后的工作流控制状态。
        """
        _write_conn(tx).execute(
            "UPDATE wf_workflows SET revision=?,data=? WHERE id=?",
            (workflow.revision_id, _dump(workflow), workflow.workflow_id),
        )

    def get_revision(self, tx: ReadTx, workflow_id: str, revision_id: str) -> Revision | None:
        """
        读取属于指定工作流的不可变修订；内容损坏无法解析时抛出 `read_failed` 拒绝异常。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param workflow_id: 工作流标识。
        :param revision_id: 修订标识。
        :return: 找到时返回修订对象，不存在时返回 None。
        :raises Rejected: 修订 JSON 无法按共享合同反序列化时抛出。
        """
        row = (
            _read_conn(tx)
            .execute("SELECT data FROM wf_revisions WHERE id=? AND workflow=?", (revision_id, workflow_id))
            .fetchone()
        )
        if row is None:
            return None
        unreadable = Problem("read_failed", "工作流修订内容无法读取", workflow_id=workflow_id, revision_id=revision_id)
        try:
            return _load(Revision, row[0])
        except ValidationError as exc:
            raise Rejected(unreadable) from exc

    def insert_revision(self, tx: WriteTx, revision: Revision) -> None:
        """
        追加不可变工作流修订记录。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param revision: 待保存的整图修订。
        """
        _write_conn(tx).execute(
            "INSERT INTO wf_revisions VALUES (?,?,?)",
            (revision.revision_id, revision.workflow_id, _dump(revision)),
        )

    def get_draft_state(self, tx: ReadTx, workflow_id: str) -> WorkflowDraftState:
        """
        读取指定工作流的草稿状态及服务端最新单调序号；无活动草稿时 `draft` 为空。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param workflow_id: 工作流标识。
        :return: 草稿状态对象。
        """
        row = (
            _read_conn(tx)
            .execute(
                "SELECT base_revision, draft_version, has_draft, updated_at, data FROM wf_drafts WHERE workflow=?",
                (workflow_id,),
            )
            .fetchone()
        )
        if row is None:
            return WorkflowDraftState(workflow_id, 0, None)
        base_revision, draft_version, has_draft, updated_at_raw, data_raw = row
        if not has_draft:
            return WorkflowDraftState(workflow_id, int(draft_version), None)
        draft = WorkflowDraft(
            workflow_id=workflow_id,
            base_revision_id=str(base_revision),
            draft_version=int(draft_version),
            updated_at=_load(datetime, updated_at_raw),
            graph=_load(Graph, data_raw),
        )
        return WorkflowDraftState(workflow_id, int(draft_version), draft)

    def save_draft(
        self,
        tx: WriteTx,
        workflow_id: str,
        base_revision_id: str,
        draft_version: int,
        updated_at: datetime,
        graph: Graph,
    ) -> WorkflowDraft:
        """
        以单调草稿序号暂存未完成画布；迟到或重复序号不得覆盖更新内容或复活已放弃草稿。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param workflow_id: 工作流标识。
        :param base_revision_id: 编辑起始所依据的正式修订标识。
        :param draft_version: 客户端递增暂存序号，必须严格大于当前服务端序号。
        :param updated_at: 暂存时间。
        :param graph: 待暂存的草稿图。
        :return: 持久化后的草稿对象。
        :raises Rejected: 暂存序号落后或等于服务端最新序号时抛出 `revision_conflict`。
        """
        conn = _write_conn(tx)
        row = conn.execute("SELECT draft_version FROM wf_drafts WHERE workflow=?", (workflow_id,)).fetchone()
        current_version = int(row[0]) if row is not None else 0
        if draft_version <= current_version:
            raise Rejected(
                Problem(
                    "revision_conflict",
                    "草稿暂存序号已过时，未覆盖更新内容",
                    workflow_id=workflow_id,
                    current_draft_version=current_version,
                )
            )
        conn.execute(
            "INSERT INTO wf_drafts (workflow, base_revision, draft_version, has_draft, updated_at, data) "
            "VALUES (?, ?, ?, 1, ?, ?) "
            "ON CONFLICT(workflow) DO UPDATE SET "
            "base_revision=excluded.base_revision, "
            "draft_version=excluded.draft_version, "
            "has_draft=1, "
            "updated_at=excluded.updated_at, "
            "data=excluded.data",
            (workflow_id, base_revision_id, draft_version, _dump(updated_at), _dump(graph)),
        )
        return WorkflowDraft(workflow_id, base_revision_id, draft_version, updated_at, graph)

    def discard_draft(
        self,
        tx: WriteTx,
        workflow_id: str,
        base_revision_id: str,
        updated_at: datetime,
        draft_version: int | None = None,
    ) -> WorkflowDraftState:
        """
        放弃当前活动草稿并推进墓碑序号，防止在途迟到暂存复活已放弃内容。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param workflow_id: 工作流标识。
        :param base_revision_id: 当前正式修订标识。
        :param updated_at: 放弃时间。
        :param draft_version: 可选的客户端放弃序号；若落后于更新的活动草稿则拒绝。
        :return: 放弃后的空草稿状态及新序号。
        :raises Rejected: 指定序号落后于更新的活动草稿时抛出 `revision_conflict`。
        """
        conn = _write_conn(tx)
        row = conn.execute(
            "SELECT draft_version, has_draft FROM wf_drafts WHERE workflow=?",
            (workflow_id,),
        ).fetchone()
        current_version = int(row[0]) if row is not None else 0
        has_active = bool(row[1]) if row is not None else False
        if draft_version is not None and has_active and draft_version < current_version:
            raise Rejected(
                Problem(
                    "revision_conflict",
                    "存在更新的草稿编辑，放弃请求已过时",
                    workflow_id=workflow_id,
                    current_draft_version=current_version,
                )
            )
        next_version = max(current_version + 1, draft_version) if draft_version is not None else current_version + 1
        conn.execute(
            "INSERT INTO wf_drafts (workflow, base_revision, draft_version, has_draft, updated_at, data) "
            "VALUES (?, ?, ?, 0, ?, '{}') "
            "ON CONFLICT(workflow) DO UPDATE SET "
            "base_revision=excluded.base_revision, "
            "draft_version=excluded.draft_version, "
            "has_draft=0, "
            "updated_at=excluded.updated_at, "
            "data='{}'",
            (workflow_id, base_revision_id, next_version, _dump(updated_at)),
        )
        return WorkflowDraftState(workflow_id, next_version, None)

    def clear_draft_up_to(
        self,
        tx: WriteTx,
        workflow_id: str,
        new_revision_id: str,
        draft_version: int,
        updated_at: datetime,
    ) -> None:
        """
        正式保存成功后，仅清理序号不高于 `draft_version` 的草稿并写入墓碑；若有更新草稿则保留。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param workflow_id: 工作流标识。
        :param new_revision_id: 刚保存的新正式修订标识。
        :param draft_version: 本次正式保存对应的草稿序号。
        :param updated_at: 正式保存时间。
        """
        conn = _write_conn(tx)
        row = conn.execute(
            "SELECT draft_version, has_draft FROM wf_drafts WHERE workflow=?",
            (workflow_id,),
        ).fetchone()
        if row is not None:
            current_version, has_active = int(row[0]), bool(row[1])
            if has_active and current_version > draft_version:
                return
            next_version = max(current_version, draft_version)
        else:
            next_version = draft_version
        conn.execute(
            "INSERT INTO wf_drafts (workflow, base_revision, draft_version, has_draft, updated_at, data) "
            "VALUES (?, ?, ?, 0, ?, '{}') "
            "ON CONFLICT(workflow) DO UPDATE SET "
            "base_revision=excluded.base_revision, "
            "draft_version=excluded.draft_version, "
            "has_draft=0, "
            "updated_at=excluded.updated_at, "
            "data='{}'",
            (workflow_id, new_revision_id, next_version, _dump(updated_at)),
        )

    def list_current_revisions(self, tx: ReadTx) -> tuple[tuple[Workflow, Revision], ...]:
        """
        按工作流标识升序返回每张工作流的当前控制状态及当前修订（不包含历史修订）。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :return: `(工作流, 当前修订)` 二元组序列。
        """
        rows = _read_conn(tx).execute(
            "SELECT w.data, r.data FROM wf_workflows w JOIN wf_revisions r ON w.revision=r.id ORDER BY w.id"
        )
        return tuple((_load(Workflow, wf_data), _load(Revision, rev_data)) for wf_data, rev_data in rows)

    def list_entry_ids(self, tx: ReadTx, workflow_id: str) -> set[str]:
        """
        返回指定工作流当前登记的全部触发入口标识集合。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param workflow_id: 工作流标识。
        :return: 入口标识集合。
        """
        rows = _read_conn(tx).execute("SELECT entry FROM wf_entries WHERE workflow=?", (workflow_id,))
        return {row[0] for row in rows}

    def get_entry(self, tx: ReadTx, workflow_id: str, entry_id: str) -> EntryRecord | None:
        """
        读取工作流中单个触发入口的控制状态和配置。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param workflow_id: 工作流标识。
        :param entry_id: 入口标识。
        :return: 找到时返回入口记录，不存在时返回 None。
        """
        row = (
            _read_conn(tx)
            .execute(
                "SELECT entry,name,paused,live_authorized,simulated_authorized,config "
                "FROM wf_entries WHERE workflow=? AND entry=?",
                (workflow_id, entry_id),
            )
            .fetchone()
        )
        if row is None:
            return None
        return EntryRecord(row[0], row[1], bool(row[2]), bool(row[3]), bool(row[4]), _load(TriggerNode, row[5]))

    def upsert_entry(self, tx: WriteTx, workflow_id: str, entry_id: str, config: TriggerNode) -> None:
        """
        新增或更新触发入口的名称与配置；新增入口默认暂停且两项授权关闭，既有入口保留原暂停与授权状态。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param workflow_id: 工作流标识。
        :param entry_id: 稳定入口标识。
        :param config: 入口节点配置。
        """
        _write_conn(tx).execute(
            "INSERT INTO wf_entries (workflow,entry,name,paused,live_authorized,simulated_authorized,config) "
            "VALUES (?,?,?,1,0,0,?) "
            "ON CONFLICT(workflow,entry) DO UPDATE SET name=excluded.name, config=excluded.config",
            (workflow_id, entry_id, config.name, _dump(config)),
        )

    def delete_entry(self, tx: WriteTx, workflow_id: str, entry_id: str) -> None:
        """
        删除已从当前修订移除的触发入口记录。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param workflow_id: 工作流标识。
        :param entry_id: 待删除入口标识。
        """
        _write_conn(tx).execute("DELETE FROM wf_entries WHERE workflow=? AND entry=?", (workflow_id, entry_id))

    def list_entries_page(
        self, tx: ReadTx, workflow_id: str, *, offset: int = 0, limit: int = 50
    ) -> tuple[tuple[EntryRecord, ...], int]:
        """
        按创建顺序分页读取指定工作流的触发入口记录及总数。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param workflow_id: 工作流标识。
        :param offset: 偏移条数。
        :param limit: 返回条数上限。
        :return: `(当前页入口记录元组, 总数)`。
        """
        conn = _read_conn(tx)
        total = int(conn.execute("SELECT count(*) FROM wf_entries WHERE workflow=?", (workflow_id,)).fetchone()[0])
        rows = conn.execute(
            "SELECT entry,name,paused,live_authorized,simulated_authorized,config "
            "FROM wf_entries WHERE workflow=? ORDER BY rowid LIMIT ? OFFSET ?",
            (workflow_id, limit, offset),
        ).fetchall()
        return (
            tuple(
                EntryRecord(eid, name, bool(paused), bool(live_auth), bool(sim_auth), _load(TriggerNode, cfg))
                for eid, name, paused, live_auth, sim_auth, cfg in rows
            ),
            total,
        )

    def set_entry_paused(self, tx: WriteTx, workflow_id: str, entry_id: str, paused: bool) -> None:
        """
        更新单个触发入口的暂停状态。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param workflow_id: 工作流标识。
        :param entry_id: 入口标识。
        :param paused: True 表示暂停，False 表示恢复。
        """
        _write_conn(tx).execute(
            "UPDATE wf_entries SET paused=? WHERE workflow=? AND entry=?",
            (int(paused), workflow_id, entry_id),
        )

    def set_entry_authorized(
        self, tx: WriteTx, workflow_id: str, entry_id: str, environment: TradingEnvironment, authorized: bool
    ) -> None:
        """
        按交易环境更新单个触发入口的提交授权状态。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param workflow_id: 工作流标识。
        :param entry_id: 入口标识。
        :param environment: 目标交易环境（live 或 simulated）。
        :param authorized: True 表示允许新轮提交，False 表示禁止。
        """
        column = "live_authorized" if environment == "live" else "simulated_authorized"
        _write_conn(tx).execute(
            f"UPDATE wf_entries SET {column}=? WHERE workflow=? AND entry=?",
            (int(authorized), workflow_id, entry_id),
        )

    def set_workflow_entries_paused(self, tx: WriteTx, workflow_id: str, paused: bool) -> None:
        """
        批量设置指定工作流下所有入口的暂停状态，不改变实盘与模拟提交授权。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param workflow_id: 工作流标识。
        :param paused: True 表示全部暂停，False 表示全部恢复运行。
        """
        _write_conn(tx).execute(
            "UPDATE wf_entries SET paused=? WHERE workflow=?",
            (int(paused), workflow_id),
        )

    def set_workflow_entries_authorized(
        self,
        tx: WriteTx,
        workflow_id: str,
        authorized: bool,
        *,
        environment: TradingEnvironment | None = None,
    ) -> None:
        """
        批量设置指定工作流下所有入口的提交授权状态；指定环境时仅更新该环境，未指定时同时更新两项授权。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param workflow_id: 工作流标识。
        :param authorized: 目标提交授权状态。
        :param environment: 可选交易环境；为空时同时设置实盘和模拟授权。
        """
        if environment is None:
            _write_conn(tx).execute(
                "UPDATE wf_entries SET live_authorized=?,simulated_authorized=? WHERE workflow=?",
                (int(authorized), int(authorized), workflow_id),
            )
            return
        column = "live_authorized" if environment == "live" else "simulated_authorized"
        _write_conn(tx).execute(
            f"UPDATE wf_entries SET {column}=? WHERE workflow=?",
            (int(authorized), workflow_id),
        )

    def reset_workflow_entries_on_restore(self, tx: WriteTx, workflow_id: str) -> None:
        """
        归档图恢复时将全部入口重置为暂停且两项授权关闭。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param workflow_id: 工作流标识。
        """
        _write_conn(tx).execute(
            "UPDATE wf_entries SET paused=1,live_authorized=0,simulated_authorized=0 WHERE workflow=?",
            (workflow_id,),
        )

    def list_schedulable_entries(self, tx: ReadTx) -> tuple[SchedulableEntry, ...]:
        """
        读取当前未暂停且所属工作流未归档的非手动触发入口，按创建顺序返回。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :return: 可参与自动调度检查的入口元组。
        """
        rows = (
            _read_conn(tx)
            .execute(
                "SELECT e.entry,e.config,e.live_authorized,e.simulated_authorized,w.data FROM wf_entries e "
                "JOIN wf_workflows w ON w.id=e.workflow WHERE e.paused=0 "
                "AND json_extract(e.config,'$.schedule.mode')!='manual' "
                "AND json_extract(w.data,'$.archived')=0 ORDER BY e.rowid"
            )
            .fetchall()
        )
        return tuple(
            SchedulableEntry(_load(Workflow, wf_data), eid, bool(live_auth), bool(sim_auth), _load(TriggerNode, cfg))
            for eid, cfg, live_auth, sim_auth, wf_data in rows
        )

    def has_schedule_check(self, tx: ReadTx, workflow_id: str, entry_id: str, scheduled_iso: str) -> bool:
        """
        判断指定入口在给定北京时间整秒格点是否已经执行过调度检查。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param workflow_id: 工作流标识。
        :param entry_id: 入口标识。
        :param scheduled_iso: 北京时间整秒 ISO 字符串。
        :return: 已检查返回 True，否则返回 False。
        """
        return (
            _read_conn(tx)
            .execute(
                "SELECT 1 FROM wf_schedule_checks WHERE workflow=? AND entry=? AND scheduled=?",
                (workflow_id, entry_id, scheduled_iso),
            )
            .fetchone()
            is not None
        )

    def record_schedule_admission(
        self, tx: WriteTx, workflow_id: str, entry_id: str, scheduled_iso: str, run_id: str
    ) -> None:
        """
        记录某入口在指定整秒格点成功接纳轮次的调度检查结果。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param workflow_id: 工作流标识。
        :param entry_id: 入口标识。
        :param scheduled_iso: 北京时间整秒 ISO 字符串。
        :param run_id: 接纳产生的轮次标识。
        """
        _write_conn(tx).execute(
            "INSERT INTO wf_schedule_checks VALUES (?,?,?,0,?)",
            (workflow_id, entry_id, scheduled_iso, _dump(run_id)),
        )

    def record_schedule_skip(
        self, tx: WriteTx, workflow_id: str, entry_id: str, scheduled_iso: str, skip: ScheduleSkip
    ) -> None:
        """
        记录某入口在指定整秒格点跳过接纳的原因与依据。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param workflow_id: 工作流标识。
        :param entry_id: 入口标识。
        :param scheduled_iso: 北京时间整秒 ISO 字符串。
        :param skip: 跳过记录对象。
        """
        _write_conn(tx).execute(
            "INSERT INTO wf_schedule_checks VALUES (?,?,?,1,?)",
            (workflow_id, entry_id, scheduled_iso, _dump(skip)),
        )

    def list_skips_page(
        self, tx: ReadTx, workflow_id: str, entry_id: str, *, offset: int = 0, limit: int = 50
    ) -> tuple[tuple[ScheduleSkip, ...], int]:
        """
        按预定时间倒序分页读取指定入口的实际跳过记录及总数。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param workflow_id: 工作流标识。
        :param entry_id: 入口标识。
        :param offset: 偏移条数。
        :param limit: 返回条数上限。
        :return: `(当前页跳过记录元组, 总数)`。
        """
        conn = _read_conn(tx)
        total = int(
            conn.execute(
                "SELECT count(*) FROM wf_schedule_checks WHERE workflow=? AND entry=? AND skipped=1",
                (workflow_id, entry_id),
            ).fetchone()[0]
        )
        rows = conn.execute(
            "SELECT data FROM wf_schedule_checks WHERE workflow=? AND entry=? AND skipped=1 "
            "ORDER BY scheduled DESC LIMIT ? OFFSET ?",
            (workflow_id, entry_id, limit, offset),
        )
        return tuple(_load(ScheduleSkip, row[0]) for row in rows), total

    def get_run(self, tx: ReadTx, run_id: str) -> Run | None:
        """
        按轮次标识读取轮次当前状态。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param run_id: 轮次标识。
        :return: 找到时返回轮次对象，不存在时返回 None。
        """
        row = _read_conn(tx).execute("SELECT data FROM wf_runs WHERE id=?", (run_id,)).fetchone()
        return _load(Run, row[0]) if row is not None else None

    def find_run_by_trigger(self, tx: ReadTx, workflow_id: str, entry_id: str, trigger_id: str) -> Run | None:
        """
        按 `(workflow_id, entry_id, trigger_id)` 查询已接纳轮次，用于手动触发幂等去重。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param workflow_id: 工作流标识。
        :param entry_id: 入口标识。
        :param trigger_id: 触发幂等标识。
        :return: 已接纳时返回原轮次对象，否则返回 None。
        """
        row = (
            _read_conn(tx)
            .execute(
                "SELECT data FROM wf_runs WHERE workflow=? AND entry=? AND trigger=?",
                (workflow_id, entry_id, trigger_id),
            )
            .fetchone()
        )
        return _load(Run, row[0]) if row is not None else None

    def find_active_run_id(self, tx: ReadTx, workflow_id: str, entry_id: str) -> str | None:
        """
        查询指定入口当前活动的轮次标识（每入口至多存在一个活动轮次）。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param workflow_id: 工作流标识。
        :param entry_id: 入口标识。
        :return: 存在活动轮次时返回其 `run_id`，否则返回 None。
        """
        row = (
            _read_conn(tx)
            .execute("SELECT id FROM wf_runs WHERE workflow=? AND entry=? AND active=1", (workflow_id, entry_id))
            .fetchone()
        )
        return str(row[0]) if row is not None else None

    def list_active_runs(
        self, tx: ReadTx, *, workflow_id: str | None = None, entry_id: str | None = None
    ) -> tuple[Run, ...]:
        """
        查询活动轮次列表；可按工作流或入口缩小范围。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param workflow_id: 可选工作流标识；为空时返回全局活动轮次。
        :param entry_id: 可选入口标识；仅在同时提供 `workflow_id` 时按入口过滤。
        :return: 活动轮次元组。
        """
        conn = _read_conn(tx)
        if workflow_id is None:
            rows = conn.execute("SELECT data FROM wf_runs WHERE active=1").fetchall()
        elif entry_id is None:
            rows = conn.execute("SELECT data FROM wf_runs WHERE workflow=? AND active=1", (workflow_id,)).fetchall()
        else:
            rows = conn.execute(
                "SELECT data FROM wf_runs WHERE workflow=? AND entry=? AND active=1",
                (workflow_id, entry_id),
            ).fetchall()
        return tuple(_load(Run, row[0]) for row in rows)

    def insert_run(self, tx: WriteTx, run: Run, *, live_permitted: bool, simulated_permitted: bool) -> None:
        """
        写入新接纳的活动轮次记录，并固定本轮实盘与模拟两项提交许可初值。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param run: 新建轮次对象。
        :param live_permitted: 接纳时入口是否允许实盘提交。
        :param simulated_permitted: 接纳时入口是否允许模拟提交。
        """
        _write_conn(tx).execute(
            "INSERT INTO wf_runs VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                run.run_id,
                run.workflow_id,
                run.revision_id,
                run.entry_id,
                run.trigger_id,
                1,
                int(live_permitted),
                int(simulated_permitted),
                _dump(run),
                int(run.details_pruned),
            ),
        )

    def list_prunable_runs(self, tx: ReadTx) -> tuple[Run, ...]:
        """
        列出尚未清理普通逐股明细的非活动历史轮次，供保留策略维护筛选过期轮次。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :return: 非活动且未标记已清理的轮次元组。
        """
        rows = (
            _read_conn(tx)
            .execute("SELECT data FROM wf_runs WHERE active=0 AND details_pruned=0 ORDER BY rowid")
            .fetchall()
        )
        return tuple(_load(Run, row[0]) for row in rows)

    def prune_run_members(
        self,
        tx: WriteTx,
        run: Run,
        *,
        protected_securities: frozenset[tuple[str, str]],
        pruned_at: datetime,
    ) -> int:
        """
        在单轮写事务内清理指定非活动轮次中不受保护证券的 `wf_members` 行，并仅在实际删除了行时标记 `details_pruned`。
        绝不删除 `wf_runs`、`wf_results`、`wf_port_results`、`wf_revisions`、`formula_snapshot` 或受保护证券的逐股明细。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param run: 目标非活动历史轮次。
        :param protected_securities: 须长期保留明细的 `(market, code)` 证券集合。
        :param pruned_at: 本次清理记录时刻。
        :return: 实际删除的 `wf_members` 行数。
        """
        conn = _write_conn(tx)
        active_row = conn.execute("SELECT active FROM wf_runs WHERE id=?", (run.run_id,)).fetchone()
        if active_row is None or int(active_row[0]) != 0:
            return 0
        rows = conn.execute(
            "SELECT m.result, m.port, m.kind, m.ordinal, m.data "
            "FROM wf_members m JOIN wf_results r ON r.id = m.result "
            "WHERE r.run=?",
            (run.run_id,),
        ).fetchall()
        to_delete: list[tuple[str, str, str, int]] = []
        for result_id, port_id, kind, ordinal, raw in rows:
            member = _load(Member, raw)
            sec = member.security
            if (sec.market, sec.code) not in protected_securities:
                to_delete.append((str(result_id), str(port_id), str(kind), int(ordinal)))
        if not to_delete:
            return 0
        conn.executemany(
            "DELETE FROM wf_members WHERE result=? AND port=? AND kind=? AND ordinal=?",
            to_delete,
        )
        updated = replace(run, details_pruned=True, details_pruned_at=pruned_at)
        conn.execute(
            "UPDATE wf_runs SET data=?,details_pruned=1 WHERE id=? AND active=0",
            (_dump(updated), run.run_id),
        )
        return len(to_delete)

    def finish_run(self, tx: WriteTx, run: Run) -> None:
        """
        更新轮次终态并释放入口活动占用标记。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param run: 已设置终态与结束时间的轮次对象。
        """
        _write_conn(tx).execute(
            "UPDATE wf_runs SET data=?,active=0,details_pruned=? WHERE id=?",
            (_dump(run), int(run.details_pruned), run.run_id),
        )

    def revoke_entry_runs(
        self,
        tx: WriteTx,
        workflow_id: str,
        entry_id: str,
        *,
        environment: TradingEnvironment | None = None,
    ) -> frozenset[str]:
        """
        撤销指定入口下尚具提交许可的轮次，并返回被撤销的轮次标识集合；指定环境时仅撤销该环境。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param workflow_id: 工作流标识。
        :param entry_id: 入口标识。
        :param environment: 可选交易环境；为空时同时撤销实盘与模拟许可。
        :return: 本次由允许变为禁止提交的轮次标识集合。
        """
        if environment is None:
            rows = _write_conn(tx).execute(
                "UPDATE wf_runs SET live_permitted=0,simulated_permitted=0 "
                "WHERE workflow=? AND entry=? AND (live_permitted=1 OR simulated_permitted=1) RETURNING id",
                (workflow_id, entry_id),
            )
        else:
            column = "live_permitted" if environment == "live" else "simulated_permitted"
            rows = _write_conn(tx).execute(
                f"UPDATE wf_runs SET {column}=0 WHERE workflow=? AND entry=? AND {column}=1 RETURNING id",
                (workflow_id, entry_id),
            )
        return frozenset(str(run_id) for (run_id,) in rows)

    def revoke_workflow_runs(
        self, tx: WriteTx, workflow_id: str, *, environment: TradingEnvironment | None = None
    ) -> None:
        """
        撤销指定工作流下全部轮次的提交许可；指定环境时仅撤销该环境。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param workflow_id: 工作流标识。
        :param environment: 可选交易环境；为空时同时撤销实盘与模拟许可。
        """
        if environment is None:
            _write_conn(tx).execute(
                "UPDATE wf_runs SET live_permitted=0,simulated_permitted=0 WHERE workflow=?",
                (workflow_id,),
            )
            return
        column = "live_permitted" if environment == "live" else "simulated_permitted"
        _write_conn(tx).execute(f"UPDATE wf_runs SET {column}=0 WHERE workflow=?", (workflow_id,))

    def clear_all_runs_permitted(self, tx: WriteTx) -> None:
        """
        重启恢复时撤销全部轮次的实盘与模拟提交许可。

        :param tx: 调用方提供的活动可写短事务句柄。
        """
        _write_conn(tx).execute("UPDATE wf_runs SET live_permitted=0,simulated_permitted=0")

    def get_submission_gate_state(self, tx: ReadTx, workflow_id: str, run_id: str) -> SubmissionGateState | None:
        """
        读取发送前许可校验所需的入口控制与本轮按环境许可快照。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param workflow_id: 工作流标识。
        :param run_id: 轮次标识。
        :return: 找到关联入口与轮次时返回许可状态；入口已删除或轮次不匹配时返回 None。
        """
        row = (
            _read_conn(tx)
            .execute(
                "SELECT e.paused,e.live_authorized,e.simulated_authorized,r.live_permitted,r.simulated_permitted "
                "FROM wf_runs r "
                "JOIN wf_entries e ON e.workflow=r.workflow AND e.entry=r.entry "
                "WHERE r.id=? AND r.workflow=?",
                (run_id, workflow_id),
            )
            .fetchone()
        )
        if row is None:
            return None
        return SubmissionGateState(bool(row[0]), bool(row[1]), bool(row[2]), bool(row[3]), bool(row[4]))

    def is_run_active(self, tx: ReadTx, run_id: str) -> bool:
        """
        检查指定轮次当前是否仍处于活动状态。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param run_id: 轮次标识。
        :return: 活动时返回 True，否则返回 False。
        """
        row = _read_conn(tx).execute("SELECT active FROM wf_runs WHERE id=?", (run_id,)).fetchone()
        return bool(row[0]) if row is not None else False

    @staticmethod
    def _runs_where(*, workflow_id: str | None, status: str | None) -> tuple[str, tuple[Any, ...]]:
        where_parts: list[str] = []
        args: list[Any] = []
        if workflow_id is not None:
            where_parts.append("workflow=?")
            args.append(workflow_id)
        if status is not None:
            where_parts.append("json_extract(data,'$.status')=?")
            args.append(status)
        where_sql = f" WHERE {' AND '.join(where_parts)}" if where_parts else ""
        return where_sql, tuple(args)

    def list_runs_slice(
        self,
        tx: ReadTx,
        *,
        workflow_id: str | None = None,
        status: str | None = None,
        offset: int = 0,
        limit: int | None = 50,
    ) -> tuple[Run, ...]:
        """
        按接纳倒序读取轮次切片，供共享只读快照聚合使用；limit 为空时返回全部匹配轮次。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param workflow_id: 可选工作流标识。
        :param status: 可选轮次状态过滤。
        :param offset: 偏移条数。
        :param limit: 返回条数上限；为空时不限制。
        :return: 符合条件的轮次元组。
        """
        conn = _read_conn(tx)
        where_sql, args = self._runs_where(workflow_id=workflow_id, status=status)
        if limit is None:
            rows = conn.execute(f"SELECT data FROM wf_runs{where_sql} ORDER BY rowid DESC", args)
        else:
            rows = conn.execute(
                f"SELECT data FROM wf_runs{where_sql} ORDER BY rowid DESC LIMIT ? OFFSET ?",
                (*args, limit, offset),
            )
        return tuple(_load(Run, row[0]) for row in rows)

    def list_runs_page(
        self,
        tx: ReadTx,
        *,
        workflow_id: str | None = None,
        status: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[tuple[Run, ...], int]:
        """
        按接纳倒序分页读取轮次列表及过滤后总数。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param workflow_id: 可选工作流标识。
        :param status: 可选轮次状态过滤。
        :param offset: 偏移条数。
        :param limit: 返回条数上限。
        :return: `(当前页轮次元组, 过滤后总数)`。
        """
        conn = _read_conn(tx)
        where_sql, args = self._runs_where(workflow_id=workflow_id, status=status)
        total = int(conn.execute(f"SELECT count(*) FROM wf_runs{where_sql}", args).fetchone()[0])
        return (
            self.list_runs_slice(tx, workflow_id=workflow_id, status=status, offset=offset, limit=limit),
            total,
        )

    @staticmethod
    def _load_ports_for_results(conn: Connection, result_ids: tuple[str, ...]) -> dict[str, tuple[PortResult, ...]]:
        if not result_ids:
            return {}
        placeholders = ",".join("?" for _ in result_ids)
        rows = conn.execute(
            f"SELECT result, data FROM wf_port_results WHERE result IN ({placeholders}) ORDER BY rowid",
            result_ids,
        ).fetchall()
        grouped: dict[str, list[PortResult]] = {rid: [] for rid in result_ids}
        for rid, data in rows:
            grouped[str(rid)].append(_load(PortResult, data))
        return {rid: tuple(items) for rid, items in grouped.items()}

    def _hydrate_results(self, conn: Connection, raw_results: tuple[NodeResult, ...]) -> tuple[NodeResult, ...]:
        if not raw_results:
            return ()
        ports_by_result = self._load_ports_for_results(conn, tuple(item.result_id for item in raw_results))
        return tuple(replace(item, ports=ports_by_result.get(item.result_id, ())) for item in raw_results)

    def get_result(self, tx: ReadTx, result_id: str) -> NodeResult | None:
        """
        按节点结果标识读取节点状态及全部输出端口结果，区分未找到与成功空集。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param result_id: 节点结果标识。
        :return: 找到时返回节点结果对象，不存在时返回 None。
        """
        conn = _read_conn(tx)
        row = conn.execute("SELECT data FROM wf_results WHERE id=?", (result_id,)).fetchone()
        if row is None:
            return None
        return self._hydrate_results(conn, (_load(NodeResult, row[0]),))[0]

    def get_node_result(self, tx: ReadTx, run_id: str, node_id: str) -> NodeResult | None:
        """
        按 `(run_id, node_id)` 读取单轮单个节点的计算结果及全部输出端口结果。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param run_id: 轮次标识。
        :param node_id: 节点标识。
        :return: 找到时返回节点结果对象，不存在时返回 None。
        """
        conn = _read_conn(tx)
        row = conn.execute("SELECT data FROM wf_results WHERE run=? AND node=?", (run_id, node_id)).fetchone()
        if row is None:
            return None
        return self._hydrate_results(conn, (_load(NodeResult, row[0]),))[0]

    def get_port_result(self, tx: ReadTx, run_id: str, node_id: str, port_id: str) -> PortResult | None:
        """
        按 `(run_id, node_id, port_id)` 唯一定位单个输出端口的持久化结果。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param run_id: 轮次标识。
        :param node_id: 节点标识。
        :param port_id: 输出端口稳定身份。
        :return: 找到时返回出口结果对象，不存在时返回 None。
        """
        row = (
            _read_conn(tx)
            .execute(
                "SELECT data FROM wf_port_results WHERE run=? AND node=? AND port=?",
                (run_id, node_id, port_id),
            )
            .fetchone()
        )
        return _load(PortResult, row[0]) if row is not None else None

    def insert_result(self, tx: WriteTx, result: NodeResult) -> None:
        """
        写入轮次初始化的节点结果占位记录及其全部声明输出端口的占位记录。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param result: 节点结果对象（包含声明的输出端口初始状态）。
        """
        conn = _write_conn(tx)
        conn.execute(
            "INSERT INTO wf_results VALUES (?,?,?,?)",
            (result.result_id, result.run_id, result.node_id, _dump(replace(result, ports=()))),
        )
        if result.ports:
            conn.executemany(
                "INSERT INTO wf_port_results VALUES (?,?,?,?,?)",
                ((port.result_id, port.run_id, port.node_id, port.port_id, _dump(port)) for port in result.ports),
            )

    def update_result(self, tx: WriteTx, result: NodeResult) -> None:
        """
        更新节点结果状态、期限、输入依据或交接阻断原因，并同步更新该节点全部输出端口结果。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param result: 更新后的节点结果对象。
        """
        conn = _write_conn(tx)
        conn.execute(
            "UPDATE wf_results SET data=? WHERE id=?",
            (_dump(replace(result, ports=())), result.result_id),
        )
        if result.ports:
            conn.executemany(
                "INSERT INTO wf_port_results VALUES (?,?,?,?,?) "
                "ON CONFLICT(result,port) DO UPDATE SET data=excluded.data",
                ((port.result_id, port.run_id, port.node_id, port.port_id, _dump(port)) for port in result.ports),
            )

    def list_run_results(self, tx: ReadTx, run_id: str) -> tuple[NodeResult, ...]:
        """
        读取指定轮次的所有节点和输出端口结果，供轮次结束时处理仍在等待或运行的节点。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param run_id: 轮次标识。
        :return: 节点结果元组。
        """
        conn = _read_conn(tx)
        rows = conn.execute("SELECT data FROM wf_results WHERE run=? ORDER BY rowid", (run_id,)).fetchall()
        return self._hydrate_results(conn, tuple(_load(NodeResult, row[0]) for row in rows))

    def list_results_page(
        self, tx: ReadTx, run_id: str, *, offset: int = 0, limit: int = 50
    ) -> tuple[tuple[NodeResult, ...], int]:
        """
        按节点拓扑登记顺序分页读取指定轮次的节点结果（含全部输出端口结果）及总数。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param run_id: 轮次标识。
        :param offset: 偏移条数。
        :param limit: 返回条数上限。
        :return: `(当前页节点结果元组, 总数)`。
        """
        conn = _read_conn(tx)
        total = int(conn.execute("SELECT count(*) FROM wf_results WHERE run=?", (run_id,)).fetchone()[0])
        rows = conn.execute(
            "SELECT data FROM wf_results WHERE run=? ORDER BY rowid LIMIT ? OFFSET ?",
            (run_id, limit, offset),
        ).fetchall()
        return self._hydrate_results(conn, tuple(_load(NodeResult, row[0]) for row in rows)), total

    def insert_members(
        self,
        tx: WriteTx,
        result_id: str,
        members: tuple[Member, ...],
        *,
        port_id: str = "",
        kind: MemberKind = "delivered",
    ) -> None:
        """
        按顺序持久化指定结果与出口的成员切片。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param result_id: 所属节点结果标识。
        :param members: 待按序写入的成员元组。
        :param port_id: 所属输出端口标识；终端节点交付为空字符串。
        :param kind: 成员类别（`delivered` 或 `skipped`）。
        """
        if not members:
            return
        _write_conn(tx).executemany(
            "INSERT INTO wf_members VALUES (?,?,?,?,?)",
            ((result_id, port_id, kind, i, _dump(member)) for i, member in enumerate(members)),
        )

    def publish_node_result(
        self,
        tx: WriteTx,
        result: NodeResult,
        member_batches: tuple[PortMemberBatch, ...] = (),
        condition_history: tuple[ConditionHistoryRecord, ...] = (),
    ) -> None:
        """
        在单次写事务内原子写入节点的全部出口成员、全部出口结果、节点结果与条件历史；任一步骤异常均随事务整体回滚。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param result: 节点最新状态与全部输出端口结果。
        :param member_batches: 按输出端口与类别分组的待持久化成员批次元组。
        :param condition_history: 本次发布同步落盘的正式条件历史记录元组。
        """
        for batch in member_batches:
            self.insert_members(tx, result.result_id, batch.members, port_id=batch.port_id, kind=batch.kind)
        if condition_history:
            self.upsert_condition_history(tx, condition_history)
        self.update_result(tx, result)

    def list_condition_history(
        self,
        tx: ReadTx,
        workflow_id: str,
        node_id: str,
        port_id: str,
        fingerprint: str,
        trading_date: date,
    ) -> dict[tuple[str, Security], ConditionHistoryRecord]:
        """
        读取指定工作流、节点、规则端口、条件指纹与交易日下的全部正式条件历史。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param workflow_id: 工作流标识。
        :param node_id: 筛选节点标识。
        :param port_id: 规则输出端口标识。
        :param fingerprint: 条件内容规范指纹。
        :param trading_date: 北京时间交易日。
        :return: `(unit_id, security)` 到条件历史记录的映射。
        """
        rows = (
            _read_conn(tx)
            .execute(
                "SELECT data FROM wf_condition_history WHERE workflow=? AND node=? AND port=? AND fingerprint=? AND trading_date=?",
                (workflow_id, node_id, port_id, fingerprint, trading_date.isoformat()),
            )
            .fetchall()
        )
        result: dict[tuple[str, Security], ConditionHistoryRecord] = {}
        for (raw,) in rows:
            rec = _load(ConditionHistoryRecord, raw)
            result[(rec.unit_id, rec.security)] = rec
        return result

    def upsert_condition_history(
        self,
        tx: WriteTx,
        records: tuple[ConditionHistoryRecord, ...],
    ) -> None:
        """
        批量写入或更新正式条件历史记录。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param records: 待持久化的条件历史记录元组。
        """
        if not records:
            return
        _write_conn(tx).executemany(
            "INSERT INTO wf_condition_history (workflow,node,port,fingerprint,unit_id,market,code,trading_date,data) "
            "VALUES (?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(workflow,node,port,fingerprint,unit_id,market,code,trading_date) DO UPDATE SET data=excluded.data",
            (
                (
                    rec.workflow_id,
                    rec.node_id,
                    rec.port_id,
                    rec.fingerprint,
                    rec.unit_id,
                    rec.security.market,
                    rec.security.code,
                    rec.trading_date.isoformat(),
                    _dump(rec),
                )
                for rec in records
            ),
        )

    def interrupt_condition_streaks(
        self,
        tx: WriteTx,
        *,
        workflow_id: str | None = None,
        node_id: str | None = None,
        port_id: str | None = None,
        fingerprint: str | None = None,
        trading_date: date | None = None,
    ) -> None:
        """
        打断匹配范围内所有正在进行的连续满足累计，同时保留已放行记录与曾观察到明确不满足的状态。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param workflow_id: 可选限定工作流标识；为空时作用于全部工作流（用于工作台重启恢复）。
        :param node_id: 可选限定筛选节点标识。
        :param port_id: 可选限定规则端口标识。
        :param fingerprint: 可选限定条件指纹。
        :param trading_date: 可选限定交易日。
        """
        clauses: list[str] = []
        params: list[str] = []
        if workflow_id is not None:
            clauses.append("workflow=?")
            params.append(workflow_id)
        if node_id is not None:
            clauses.append("node=?")
            params.append(node_id)
        if port_id is not None:
            clauses.append("port=?")
            params.append(port_id)
        if fingerprint is not None:
            clauses.append("fingerprint=?")
            params.append(fingerprint)
        if trading_date is not None:
            clauses.append("trading_date=?")
            params.append(trading_date.isoformat())
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        conn = _write_conn(tx)
        rows = conn.execute(f"SELECT data FROM wf_condition_history{where}", tuple(params)).fetchall()
        updates: list[ConditionHistoryRecord] = []
        for (raw,) in rows:
            rec = _load(ConditionHistoryRecord, raw)
            if rec.streak_count > 0 or rec.streak_started_at is not None:
                updates.append(
                    replace(
                        rec,
                        streak_count=0,
                        streak_started_at=None,
                        last_status="interrupted",
                    )
                )
        if updates:
            self.upsert_condition_history(tx, tuple(updates))

    def list_members_page(
        self,
        tx: ReadTx,
        result_id: str,
        *,
        port_id: str = "",
        kind: MemberKind = "delivered",
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[tuple[Member, ...], int]:
        """
        按持久化序号读取指定节点结果、出口与类别的成员分页及总数。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param result_id: 节点结果标识。
        :param port_id: 输出端口标识；终端节点为空字符串。
        :param kind: 成员类别（`delivered` 或 `skipped`）。
        :param offset: 页内偏移条数。
        :param limit: 返回条数上限。
        :return: `(当前页成员元组, 该出口与类别的成员总数)`。
        """
        conn = _read_conn(tx)
        total = int(
            conn.execute(
                "SELECT count(*) FROM wf_members WHERE result=? AND port=? AND kind=?",
                (result_id, port_id, kind),
            ).fetchone()[0]
        )
        rows = conn.execute(
            "SELECT data FROM wf_members WHERE result=? AND port=? AND kind=? ORDER BY ordinal LIMIT ? OFFSET ?",
            (result_id, port_id, kind, limit, offset),
        )
        return tuple(_load(Member, row[0]) for row in rows), total

    def list_all_run_member_entries(self, tx: ReadTx, run_id: str) -> tuple[RunMemberEntry, ...]:
        """
        读取指定轮次下全部节点与出口的持久化成员记录，供按股模糊追溯使用，不触发外部数据读取。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param run_id: 轮次标识。
        :return: 成员持久化记录元组。
        """
        rows = (
            _read_conn(tx)
            .execute(
                "SELECT r.node, m.result, m.port, m.kind, m.data "
                "FROM wf_members m JOIN wf_results r ON r.id = m.result "
                "WHERE r.run=? "
                "ORDER BY r.rowid, m.rowid",
                (run_id,),
            )
            .fetchall()
        )
        return tuple(
            RunMemberEntry(
                node_id=str(node_id),
                result_id=str(result_id),
                port_id=str(port_id),
                kind="skipped" if kind == "skipped" else "delivered",
                member=_load(Member, raw),
            )
            for node_id, result_id, port_id, kind, raw in rows
        )

    def list_run_member_entries(
        self,
        tx: ReadTx,
        run_id: str,
        subject: Subject,
    ) -> tuple[RunMemberEntry, ...]:
        """
        按轮次与成员主体直接读取该成员在全部节点/出口上的持久化记录，不触发外部数据读取。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param run_id: 轮次标识。
        :param subject: 证券或持仓主体身份。
        :return: 成员持久化记录元组。
        """
        conn = _read_conn(tx)
        if isinstance(subject, PositionKey):
            rows = conn.execute(
                "SELECT r.node, m.result, m.port, m.kind, m.data "
                "FROM wf_members m JOIN wf_results r ON r.id = m.result "
                "WHERE r.run=? "
                "AND ((json_extract(m.data, '$.subject.security.market')=? "
                "AND json_extract(m.data, '$.subject.security.code')=? "
                "AND json_extract(m.data, '$.subject.unit_id')=?) "
                "OR (json_extract(m.data, '$.subject.market')=? "
                "AND json_extract(m.data, '$.subject.code')=?)) "
                "ORDER BY r.rowid, m.rowid",
                (
                    run_id,
                    subject.security.market,
                    subject.security.code,
                    subject.unit_id,
                    subject.security.market,
                    subject.security.code,
                ),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT r.node, m.result, m.port, m.kind, m.data "
                "FROM wf_members m JOIN wf_results r ON r.id = m.result "
                "WHERE r.run=? "
                "AND json_extract(m.data, '$.subject.market')=? "
                "AND json_extract(m.data, '$.subject.code')=? "
                "ORDER BY r.rowid, m.rowid",
                (run_id, subject.market, subject.code),
            ).fetchall()
        found: list[RunMemberEntry] = []
        for node_id, result_id, port_id, kind, raw in rows:
            member = _load(Member, raw)
            matched = member.subject == subject or (
                isinstance(subject, PositionKey)
                and member.security == subject.security
                and any(h.unit_id == subject.unit_id for h in member.holdings)
            )
            if matched:
                member_kind: MemberKind = "skipped" if kind == "skipped" else "delivered"
                found.append(RunMemberEntry(str(node_id), str(result_id), str(port_id), member_kind, member))
        return tuple(found)

    def list_event_entries(self, tx: ReadTx) -> tuple[EventEntryRecord, ...]:
        """
        返回全部非归档工作流中的事件触发入口（含暂停态），供事件匹配与记录使用。
        """
        rows = _read_conn(tx).execute(
            "SELECT w.data, e.entry, e.paused, e.live_authorized, e.simulated_authorized, e.config "
            "FROM wf_entries e JOIN wf_workflows w ON w.id=e.workflow "
            "WHERE json_extract(w.data,'$.archived')=0 "
            "ORDER BY e.rowid"
        )
        found: list[EventEntryRecord] = []
        for wf_data, entry_id, paused, live_auth, sim_auth, cfg_raw in rows:
            cfg = _load(TriggerNode, cfg_raw)
            if is_event_schedule(cfg.schedule):
                found.append(
                    EventEntryRecord(
                        _load(Workflow, wf_data),
                        str(entry_id),
                        bool(paused),
                        bool(live_auth),
                        bool(sim_auth),
                        cfg,
                    )
                )
        return tuple(found)

    def get_entry_event(self, tx: ReadTx, workflow_id: str, entry_id: str, event_id: str) -> EntryEvent | None:
        """
        按 `(workflow_id, entry_id, event_id)` 读取单条事件记录。
        """
        row = (
            _read_conn(tx)
            .execute(
                "SELECT data FROM wf_event_queue WHERE workflow=? AND entry=? AND event_id=?",
                (workflow_id, entry_id, event_id),
            )
            .fetchone()
        )
        return None if row is None else _load(EntryEvent, row[0])

    def insert_entry_event(self, tx: WriteTx, event: EntryEvent) -> bool:
        """
        以主键 `(workflow, entry, event_id)` 原子插入事件记录；已存在时返回 False 不覆盖。
        """
        cur = _write_conn(tx).execute(
            "INSERT OR IGNORE INTO wf_event_queue "
            "(event_id, workflow, entry, status, chain_id, created_at, expires_at, data) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                event.event_id,
                event.workflow_id,
                event.entry_id,
                event.status,
                event.chain_id,
                event.created_at.isoformat(),
                event.expires_at.isoformat() if event.expires_at is not None else None,
                _dump(event),
            ),
        )
        return cur.rowcount == 1

    def update_entry_event(self, tx: WriteTx, event: EntryEvent) -> None:
        """
        更新已存在事件记录的状态、轮次关联、去重次数或过期/阻断原因。
        """
        _write_conn(tx).execute(
            "UPDATE wf_event_queue SET status=?, expires_at=?, data=? WHERE workflow=? AND entry=? AND event_id=?",
            (
                event.status,
                event.expires_at.isoformat() if event.expires_at is not None else None,
                _dump(event),
                event.workflow_id,
                event.entry_id,
                event.event_id,
            ),
        )

    def record_event_dedup(
        self, tx: WriteTx, workflow_id: str, entry_id: str, event_id: str, at: datetime
    ) -> EntryEvent | None:
        """
        累加已存在稳定事件身份的重复送达次数，不重复排队或重复启动。
        """
        existing = self.get_entry_event(tx, workflow_id, entry_id, event_id)
        if existing is None:
            return None
        updated = replace(existing, dedup_count=existing.dedup_count + 1, updated_at=at)
        self.update_entry_event(tx, updated)
        return updated

    def list_queued_events(self, tx: ReadTx) -> tuple[EntryEvent, ...]:
        """
        按先入先出顺序返回全部排队等待处理的事件记录。
        """
        rows = _read_conn(tx).execute(
            "SELECT data FROM wf_event_queue WHERE status='queued' ORDER BY created_at ASC, rowid ASC"
        )
        return tuple(_load(EntryEvent, row[0]) for row in rows)

    def expire_queued_events(
        self,
        tx: WriteTx,
        *,
        now: datetime,
        reason: str,
        workflow_id: str | None = None,
        entry_id: str | None = None,
        only_overdue: bool = False,
    ) -> int:
        """
        将符合条件的排队事件标记为 expired 并记录原因，防止暂停、重启或超期后补发过时操作。
        """
        clauses = ["status='queued'"]
        params: list[object] = []
        if workflow_id is not None:
            clauses.append("workflow=?")
            params.append(workflow_id)
        if entry_id is not None:
            clauses.append("entry=?")
            params.append(entry_id)
        where = " AND ".join(clauses)
        conn = _write_conn(tx)
        rows = conn.execute(f"SELECT data FROM wf_event_queue WHERE {where}", tuple(params)).fetchall()
        expired_count = 0
        for (raw,) in rows:
            evt = _load(EntryEvent, raw)
            if only_overdue and (evt.expires_at is None or now < evt.expires_at):
                continue
            updated = replace(evt, status="expired", reason=reason, updated_at=now)
            self.update_entry_event(tx, updated)
            expired_count += 1
        return expired_count

    def list_entry_events_page(
        self,
        tx: ReadTx,
        workflow_id: str,
        entry_id: str,
        *,
        status: EntryEventStatus | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[tuple[EntryEvent, ...], int]:
        """
        分页读取指定事件入口的事件记录（最新记录在前），支持按处理状态过滤。
        """
        conn = _read_conn(tx)
        clauses = ["workflow=?", "entry=?"]
        params: list[object] = [workflow_id, entry_id]
        if status is not None:
            clauses.append("status=?")
            params.append(status)
        where = " AND ".join(clauses)
        total = int(conn.execute(f"SELECT COUNT(*) FROM wf_event_queue WHERE {where}", tuple(params)).fetchone()[0])
        rows = conn.execute(
            f"SELECT data FROM wf_event_queue WHERE {where} ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
        return tuple(_load(EntryEvent, row[0]) for row in rows), total

    def summarize_entry_events(self, tx: ReadTx, workflow_id: str, entry_id: str) -> tuple[int, int, EntryEvent | None]:
        """
        汇总指定事件入口的排队中数量、防循环阻断数量及最近一条事件记录。
        """
        conn = _read_conn(tx)
        row = conn.execute(
            "SELECT "
            "SUM(CASE WHEN status='queued' THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN status='loop_blocked' THEN 1 ELSE 0 END) "
            "FROM wf_event_queue WHERE workflow=? AND entry=?",
            (workflow_id, entry_id),
        ).fetchone()
        queued = int(row[0] or 0) if row is not None else 0
        blocked = int(row[1] or 0) if row is not None else 0
        latest_row = conn.execute(
            "SELECT data FROM wf_event_queue WHERE workflow=? AND entry=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (workflow_id, entry_id),
        ).fetchone()
        latest = None if latest_row is None else _load(EntryEvent, latest_row[0])
        return queued, blocked, latest

    def count_recent_entry_events(self, tx: ReadTx, workflow_id: str, entry_id: str, since: datetime) -> int:
        """
        统计指定事件入口自 since 以来已入队或派发的事件次数，用于异常高频联动保护。
        """
        row = (
            _read_conn(tx)
            .execute(
                "SELECT COUNT(*) FROM wf_event_queue "
                "WHERE workflow=? AND entry=? AND status IN ('queued','dispatched') AND created_at>=?",
                (workflow_id, entry_id, since.isoformat()),
            )
            .fetchone()
        )
        return int(row[0]) if row is not None else 0

    def count_chain_events(self, tx: ReadTx, chain_id: str) -> int:
        """
        统计同一派生链下已入队或派发的事件总数，用于异常高频联动保护。
        """
        row = (
            _read_conn(tx)
            .execute(
                "SELECT COUNT(*) FROM wf_event_queue WHERE chain_id=? AND status IN ('queued','dispatched')",
                (chain_id,),
            )
            .fetchone()
        )
        return int(row[0]) if row is not None else 0

    def list_recent_entry_events(
        self,
        tx: ReadTx,
        *,
        limit: int = 200,
    ) -> tuple[EntryEvent, ...]:
        """
        按创建时间倒序读取近期持久化事件队列记录，供试运行事件样本选择器筛选匹配真实记录。
        """
        rows = (
            _read_conn(tx)
            .execute(
                "SELECT data FROM wf_event_queue ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (limit,),
            )
            .fetchall()
        )
        return tuple(_load(EntryEvent, row[0]) for row in rows)
