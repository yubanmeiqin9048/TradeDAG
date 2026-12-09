"""
工作流 SQLite 仓储和独立只读视图；所有写操作参与调用方事务。
"""

import json
from datetime import datetime
from functools import cache
from sqlite3 import Connection
from typing import Any
from uuid import uuid4

from pydantic import TypeAdapter, ValidationError
from pydantic_core import to_jsonable_python

from contracts.common import EntryImpact, Problem, Rejected
from contracts.formulas import Reference
from contracts.runtime import ReadTx
from contracts.workflows import NodeResult, Revision, Run, Workflow
from scheduler.graph import analyze, entry_scopes, unit_ids, uses
from storage._legacy_bridge import legacy_read_conn


def create_tables(tx: Connection) -> None:
    """
    在新工作台初始化事务中创建本线表，不打开连接或提交。
    """
    for sql in (
        "CREATE TABLE wf_workflows (id TEXT PRIMARY KEY, revision TEXT NOT NULL, data TEXT NOT NULL)",
        "CREATE TABLE wf_revisions (id TEXT PRIMARY KEY, workflow TEXT NOT NULL REFERENCES wf_workflows(id), data TEXT NOT NULL)",
        "CREATE TABLE wf_entries (workflow TEXT REFERENCES wf_workflows(id), entry TEXT, name TEXT NOT NULL, paused INTEGER NOT NULL, authorized INTEGER NOT NULL, config TEXT NOT NULL, PRIMARY KEY(workflow,entry))",
        "CREATE TABLE wf_schedule_checks (workflow TEXT NOT NULL REFERENCES wf_workflows(id), entry TEXT NOT NULL, scheduled TEXT NOT NULL, skipped INTEGER NOT NULL, data TEXT NOT NULL, PRIMARY KEY(workflow,entry,scheduled))",
        "CREATE INDEX wf_skips ON wf_schedule_checks(workflow,entry,scheduled DESC) WHERE skipped=1",
        "CREATE TABLE wf_runs (id TEXT PRIMARY KEY, workflow TEXT NOT NULL REFERENCES wf_workflows(id), revision TEXT NOT NULL REFERENCES wf_revisions(id), entry TEXT NOT NULL, trigger TEXT NOT NULL, active INTEGER NOT NULL, permitted INTEGER NOT NULL, data TEXT NOT NULL)",
        "CREATE UNIQUE INDEX wf_trigger_once ON wf_runs(workflow,entry,trigger)",
        "CREATE UNIQUE INDEX wf_one_active ON wf_runs(workflow,entry) WHERE active=1",
        "CREATE TABLE wf_results (id TEXT PRIMARY KEY, run TEXT NOT NULL REFERENCES wf_runs(id), node TEXT NOT NULL, data TEXT NOT NULL, UNIQUE(run,node))",
        "CREATE TABLE wf_members (result TEXT NOT NULL REFERENCES wf_results(id), ordinal INTEGER NOT NULL, data TEXT NOT NULL, PRIMARY KEY(result,ordinal))",
    ):
        tx.execute(sql)


def identity() -> str:
    """
    创建不携带业务含义的新标识。
    """
    return uuid4().hex


def dump(value: object) -> str:
    """
    生成稳定 JSON 用于持久化。
    """
    return json.dumps(
        to_jsonable_python(value), ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")
    )


@cache
def _adapter(model: type) -> TypeAdapter[Any]:
    return TypeAdapter(model)


def load[T](model: type[T], data: str) -> T:
    """
    按共享类型恢复业务资源，不执行数据库内代码。
    """
    return _adapter(model).validate_json(data)


def one[T](tx: ReadTx, model: type[T], sql: str, args: tuple) -> T:
    """
    读取一项资源，不存在时拒绝而不是返回空页。
    """
    row = legacy_read_conn(tx).execute(sql, args).fetchone()
    if row is None:
        raise Rejected(Problem("not_found", "未找到指定工作流资源"))
    return load(model, row[0])


def workflow(tx: ReadTx, wid: str) -> Workflow:
    """
    读取当前控制状态。
    """
    return one(tx, Workflow, "SELECT data FROM wf_workflows WHERE id=?", (wid,))


WORKFLOW_SUMMARY_DATA = (
    "json_set(w.data, '$.authorized', json(CASE WHEN "
    "EXISTS (SELECT 1 FROM wf_entries e WHERE e.workflow=w.id) AND NOT EXISTS "
    "(SELECT 1 FROM wf_entries e WHERE e.workflow=w.id AND e.authorized=0) "
    "THEN 'true' ELSE 'false' END))"
)


def workflow_summary(tx: ReadTx, wid: str) -> Workflow:
    """
    读取对外状态；提交许可汇总为非空且所有入口均允许。
    """
    return one(tx, Workflow, f"SELECT {WORKFLOW_SUMMARY_DATA} FROM wf_workflows w WHERE w.id=?", (wid,))


def revision(tx: ReadTx, wid: str, rid: str) -> Revision:
    """
    读取属于指定图的不可变修订。缺失和无法解析分别返回可定位的拒绝原因。
    """
    row = legacy_read_conn(tx).execute("SELECT data FROM wf_revisions WHERE id=? AND workflow=?", (rid, wid)).fetchone()
    if row is None:
        raise Rejected(Problem("not_found", "未找到指定工作流的修订", workflow_id=wid, revision_id=rid))
    unreadable = Problem("read_failed", "工作流修订内容无法读取", workflow_id=wid, revision_id=rid)
    try:
        return load(Revision, row[0])
    except ValidationError as exc:
        raise Rejected(unreadable) from exc


def run_by_id(tx: ReadTx, rid: str) -> Run:
    """
    读取轮次当前进度。
    """
    return one(tx, Run, "SELECT data FROM wf_runs WHERE id=?", (rid,))


def result_by_id(tx: ReadTx, rid: str) -> NodeResult:
    """
    读取节点状态，区分未找到与成功空集。
    """
    return one(tx, NodeResult, "SELECT data FROM wf_results WHERE id=?", (rid,))


def _current(tx: ReadTx):
    for (data,) in legacy_read_conn(tx).execute(
        "SELECT r.data FROM wf_workflows w JOIN wf_revisions r ON w.revision=r.id ORDER BY w.id"
    ):
        yield load(Revision, data)


class WorkflowReferences:
    """
    P03/P05 在自己的事务读取当前整图（含禁用节点），不包含历史修订。
    """

    def references(self, tx: ReadTx, formula_id: str) -> tuple[Reference, ...]:
        """
        返回所有保存引用，归档不删除公式依据。
        """
        references = []
        for r in _current(tx):
            steps = analyze(r.graph)
            matches = [(s, u) for s in steps for u in uses(s.node.config) if u.formula_id == formula_id]
            if not matches:
                continue
            name = workflow(tx, r.workflow_id).name
            coverage: dict[str, list[EntryImpact]] = {}
            for eid, (config, scope) in entry_scopes(r.graph, steps).items():
                entry = EntryImpact(r.workflow_id, name, eid, config.name, "updated")
                for step in scope:
                    coverage.setdefault(step.node.node_id, []).append(entry)
            references.extend(
                Reference(
                    r.workflow_id, r.revision_id, s.node.node_id, s.context, u, tuple(coverage.get(s.node.node_id, ()))
                )
                for s, u in matches
            )
        return tuple(references)

    def unit_references(self, tx: ReadTx, unit_id: str) -> tuple[str, ...]:
        """
        列出有效单元引用的图；归档图恢复前重新校验。
        """
        return tuple(
            r.workflow_id
            for r in _current(tx)
            if not workflow(tx, r.workflow_id).archived and any(unit_id in unit_ids(n.config) for n in r.graph.nodes)
        )


class SubmissionGate:
    """
    发送事务中校验控制状态及本轮许可；保存新修订不撤销旧轮。
    """

    def require_submission(self, tx: ReadTx, workflow_id: str, run_id: str, now: datetime) -> None:
        """
        关闭授权后再开启不恢复任何旧轮；计划自身期限由执行方另行校验。
        """
        w = workflow(tx, workflow_id)
        r = run_by_id(tx, run_id)
        if w.archived or w.paused:
            raise Rejected(Problem("paused", "工作流已暂停或归档"))
        entry = (
            legacy_read_conn(tx)
            .execute(
                "SELECT e.paused,e.authorized,r.permitted FROM wf_runs r "
                "JOIN wf_entries e ON e.workflow=r.workflow AND e.entry=r.entry "
                "WHERE r.id=? AND r.workflow=?",
                (run_id, workflow_id),
            )
            .fetchone()
        )
        if entry is None or not entry[1] or not entry[2]:
            raise Rejected(Problem("unauthorized", "本轮未获提交授权", workflow_id, entry_id=r.entry_id))
        if entry[0]:
            raise Rejected(Problem("paused", "入口已暂停", workflow_id, entry_id=r.entry_id))
        if now >= r.deadline or r.status not in ("running", "succeeded", "partial"):
            raise Rejected(Problem("expired", "轮次依据已失效"))
