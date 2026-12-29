from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from sqlite3 import Connection
from typing import Any, Literal

from pydantic import ValidationError
from tradedag_sdk.types import BEIJING, PositionKey, Problem, Rejected, Security, Subject

from tradedag.kernel.tx import ReadTx, WriteTx
from tradedag.kernel.types import SortOrder
from tradedag.platform.db import ChangeRule, SchemaComponent, canonical_json, load_json, read_conn, write_conn
from tradedag.trading.models import TradingEnvironment

from .models import (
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

type MemberKind = Literal["delivered", "skipped"]

_SQL_SORT_DIR: dict[SortOrder, Literal["ASC", "DESC"]] = {"asc": "ASC", "desc": "DESC"}


@dataclass(frozen=True)
class PortMemberBatch:
    port_id: str
    kind: MemberKind
    members: tuple[Member, ...]


@dataclass(frozen=True)
class RunMemberEntry:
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
    entry_id: str
    name: str
    paused: bool
    live_authorized: bool
    simulated_authorized: bool
    config: TriggerNode


@dataclass(frozen=True)
class SchedulableEntry:
    workflow: Workflow
    entry_id: str
    live_authorized: bool
    simulated_authorized: bool
    config: TriggerNode


@dataclass(frozen=True)
class EventEntryRecord:
    workflow: Workflow
    entry_id: str
    paused: bool
    live_authorized: bool
    simulated_authorized: bool
    config: TriggerNode


@dataclass(frozen=True)
class SubmissionGateState:
    entry_paused: bool
    entry_live_authorized: bool
    entry_simulated_authorized: bool
    run_live_permitted: bool
    run_simulated_permitted: bool


def install_workflows_tables(conn: Connection) -> None:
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
    def get_workflow(self, tx: ReadTx, workflow_id: str) -> Workflow | None:
        row = read_conn(tx).execute("SELECT data FROM wf_workflows WHERE id=?", (workflow_id,)).fetchone()
        return load_json(Workflow, row[0]) if row is not None else None

    def get_workflow_summary(self, tx: ReadTx, workflow_id: str) -> Workflow | None:
        row = (
            read_conn(tx)
            .execute(f"SELECT {_WORKFLOW_SUMMARY_DATA} FROM wf_workflows w WHERE w.id=?", (workflow_id,))
            .fetchone()
        )
        return load_json(Workflow, row[0]) if row is not None else None

    def list_workflow_summaries_slice(self, tx: ReadTx, *, offset: int = 0, limit: int = 50) -> tuple[Workflow, ...]:
        rows = read_conn(tx).execute(
            f"SELECT {_WORKFLOW_SUMMARY_DATA} FROM wf_workflows w ORDER BY w.rowid LIMIT ? OFFSET ?",
            (limit, offset),
        )
        return tuple(load_json(Workflow, row[0]) for row in rows)

    def list_workflow_summaries(
        self, tx: ReadTx, *, offset: int = 0, limit: int = 50
    ) -> tuple[tuple[Workflow, ...], int]:
        total = int(read_conn(tx).execute("SELECT count(*) FROM wf_workflows").fetchone()[0])
        return self.list_workflow_summaries_slice(tx, offset=offset, limit=limit), total

    def list_all_workflows(self, tx: ReadTx) -> tuple[Workflow, ...]:
        rows = read_conn(tx).execute("SELECT data FROM wf_workflows ORDER BY rowid").fetchall()
        return tuple(load_json(Workflow, row[0]) for row in rows)

    def list_all_workflow_summaries(self, tx: ReadTx) -> tuple[Workflow, ...]:
        rows = read_conn(tx).execute(f"SELECT {_WORKFLOW_SUMMARY_DATA} FROM wf_workflows w ORDER BY w.rowid").fetchall()
        return tuple(load_json(Workflow, row[0]) for row in rows)

    def count_active_and_running_workflows(self, tx: ReadTx) -> tuple[int, int]:
        row = (
            read_conn(tx)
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
        rows = read_conn(tx).execute(
            "SELECT id, json_extract(data,'$.name'), json_extract(data,'$.archived') FROM wf_workflows ORDER BY rowid"
        )
        return tuple((str(wid), str(name or wid), bool(archived)) for wid, name, archived in rows)

    def list_workflow_node_names(self, tx: ReadTx) -> dict[tuple[str, str], str]:
        rows = read_conn(tx).execute("SELECT w.id, r.data FROM wf_workflows w JOIN wf_revisions r ON w.revision=r.id")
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
        lo = (trading_date - timedelta(days=1)).isoformat()
        hi = (trading_date + timedelta(days=1)).isoformat()
        rows = read_conn(tx).execute(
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
        write_conn(tx).execute(
            "INSERT INTO wf_workflows VALUES (?,?,?)",
            (workflow.workflow_id, workflow.revision_id, canonical_json(workflow)),
        )

    def update_workflow(self, tx: WriteTx, workflow: Workflow) -> None:
        write_conn(tx).execute(
            "UPDATE wf_workflows SET revision=?,data=? WHERE id=?",
            (workflow.revision_id, canonical_json(workflow), workflow.workflow_id),
        )

    def get_revision(self, tx: ReadTx, workflow_id: str, revision_id: str) -> Revision | None:
        row = (
            read_conn(tx)
            .execute("SELECT data FROM wf_revisions WHERE id=? AND workflow=?", (revision_id, workflow_id))
            .fetchone()
        )
        if row is None:
            return None
        unreadable = Problem("read_failed", "工作流修订内容无法读取", workflow_id=workflow_id, revision_id=revision_id)
        try:
            return load_json(Revision, row[0])
        except ValidationError as exc:
            raise Rejected(unreadable) from exc

    def insert_revision(self, tx: WriteTx, revision: Revision) -> None:
        write_conn(tx).execute(
            "INSERT INTO wf_revisions VALUES (?,?,?)",
            (revision.revision_id, revision.workflow_id, canonical_json(revision)),
        )

    def get_draft_state(self, tx: ReadTx, workflow_id: str) -> WorkflowDraftState:
        row = (
            read_conn(tx)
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
            updated_at=load_json(datetime, updated_at_raw),
            graph=load_json(Graph, data_raw),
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
        conn = write_conn(tx)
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
            (workflow_id, base_revision_id, draft_version, canonical_json(updated_at), canonical_json(graph)),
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
        conn = write_conn(tx)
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
            (workflow_id, base_revision_id, next_version, canonical_json(updated_at)),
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
        conn = write_conn(tx)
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
            (workflow_id, new_revision_id, next_version, canonical_json(updated_at)),
        )

    def list_current_revisions(self, tx: ReadTx) -> tuple[tuple[Workflow, Revision], ...]:
        rows = read_conn(tx).execute(
            "SELECT w.data, r.data FROM wf_workflows w JOIN wf_revisions r ON w.revision=r.id ORDER BY w.id"
        )
        return tuple((load_json(Workflow, wf_data), load_json(Revision, rev_data)) for wf_data, rev_data in rows)

    def list_entry_ids(self, tx: ReadTx, workflow_id: str) -> set[str]:
        rows = read_conn(tx).execute("SELECT entry FROM wf_entries WHERE workflow=?", (workflow_id,))
        return {row[0] for row in rows}

    def get_entry(self, tx: ReadTx, workflow_id: str, entry_id: str) -> EntryRecord | None:
        row = (
            read_conn(tx)
            .execute(
                "SELECT entry,name,paused,live_authorized,simulated_authorized,config "
                "FROM wf_entries WHERE workflow=? AND entry=?",
                (workflow_id, entry_id),
            )
            .fetchone()
        )
        if row is None:
            return None
        return EntryRecord(row[0], row[1], bool(row[2]), bool(row[3]), bool(row[4]), load_json(TriggerNode, row[5]))

    def upsert_entry(self, tx: WriteTx, workflow_id: str, entry_id: str, config: TriggerNode) -> None:
        write_conn(tx).execute(
            "INSERT INTO wf_entries (workflow,entry,name,paused,live_authorized,simulated_authorized,config) "
            "VALUES (?,?,?,1,0,0,?) "
            "ON CONFLICT(workflow,entry) DO UPDATE SET name=excluded.name, config=excluded.config",
            (workflow_id, entry_id, config.name, canonical_json(config)),
        )

    def delete_entry(self, tx: WriteTx, workflow_id: str, entry_id: str) -> None:
        write_conn(tx).execute("DELETE FROM wf_entries WHERE workflow=? AND entry=?", (workflow_id, entry_id))

    def list_entries_page(
        self, tx: ReadTx, workflow_id: str, *, offset: int = 0, limit: int = 50
    ) -> tuple[tuple[EntryRecord, ...], int]:
        conn = read_conn(tx)
        total = int(conn.execute("SELECT count(*) FROM wf_entries WHERE workflow=?", (workflow_id,)).fetchone()[0])
        rows = conn.execute(
            "SELECT entry,name,paused,live_authorized,simulated_authorized,config "
            "FROM wf_entries WHERE workflow=? ORDER BY rowid LIMIT ? OFFSET ?",
            (workflow_id, limit, offset),
        ).fetchall()
        return (
            tuple(
                EntryRecord(eid, name, bool(paused), bool(live_auth), bool(sim_auth), load_json(TriggerNode, cfg))
                for eid, name, paused, live_auth, sim_auth, cfg in rows
            ),
            total,
        )

    def set_entry_paused(self, tx: WriteTx, workflow_id: str, entry_id: str, paused: bool) -> None:
        write_conn(tx).execute(
            "UPDATE wf_entries SET paused=? WHERE workflow=? AND entry=?",
            (int(paused), workflow_id, entry_id),
        )

    def set_entry_authorized(
        self, tx: WriteTx, workflow_id: str, entry_id: str, environment: TradingEnvironment, authorized: bool
    ) -> None:
        column = "live_authorized" if environment == "live" else "simulated_authorized"
        write_conn(tx).execute(
            f"UPDATE wf_entries SET {column}=? WHERE workflow=? AND entry=?",
            (int(authorized), workflow_id, entry_id),
        )

    def set_workflow_entries_paused(self, tx: WriteTx, workflow_id: str, paused: bool) -> None:
        write_conn(tx).execute(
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
        if environment is None:
            write_conn(tx).execute(
                "UPDATE wf_entries SET live_authorized=?,simulated_authorized=? WHERE workflow=?",
                (int(authorized), int(authorized), workflow_id),
            )
            return
        column = "live_authorized" if environment == "live" else "simulated_authorized"
        write_conn(tx).execute(
            f"UPDATE wf_entries SET {column}=? WHERE workflow=?",
            (int(authorized), workflow_id),
        )

    def reset_workflow_entries_on_restore(self, tx: WriteTx, workflow_id: str) -> None:
        write_conn(tx).execute(
            "UPDATE wf_entries SET paused=1,live_authorized=0,simulated_authorized=0 WHERE workflow=?",
            (workflow_id,),
        )

    def list_schedulable_entries(self, tx: ReadTx) -> tuple[SchedulableEntry, ...]:
        rows = (
            read_conn(tx)
            .execute(
                "SELECT e.entry,e.config,e.live_authorized,e.simulated_authorized,w.data FROM wf_entries e "
                "JOIN wf_workflows w ON w.id=e.workflow WHERE e.paused=0 "
                "AND json_extract(e.config,'$.schedule.mode')!='manual' "
                "AND json_extract(w.data,'$.archived')=0 ORDER BY e.rowid"
            )
            .fetchall()
        )
        return tuple(
            SchedulableEntry(
                load_json(Workflow, wf_data), eid, bool(live_auth), bool(sim_auth), load_json(TriggerNode, cfg)
            )
            for eid, cfg, live_auth, sim_auth, wf_data in rows
        )

    def has_schedule_check(self, tx: ReadTx, workflow_id: str, entry_id: str, scheduled_iso: str) -> bool:
        return (
            read_conn(tx)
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
        write_conn(tx).execute(
            "INSERT INTO wf_schedule_checks VALUES (?,?,?,0,?)",
            (workflow_id, entry_id, scheduled_iso, canonical_json(run_id)),
        )

    def record_schedule_skip(
        self, tx: WriteTx, workflow_id: str, entry_id: str, scheduled_iso: str, skip: ScheduleSkip
    ) -> None:
        write_conn(tx).execute(
            "INSERT INTO wf_schedule_checks VALUES (?,?,?,1,?)",
            (workflow_id, entry_id, scheduled_iso, canonical_json(skip)),
        )

    def list_skips_page(
        self,
        tx: ReadTx,
        workflow_id: str,
        entry_id: str,
        *,
        order: SortOrder = "desc",
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[tuple[ScheduleSkip, ...], int]:
        conn = read_conn(tx)
        total = int(
            conn.execute(
                "SELECT count(*) FROM wf_schedule_checks WHERE workflow=? AND entry=? AND skipped=1",
                (workflow_id, entry_id),
            ).fetchone()[0]
        )
        direction = _SQL_SORT_DIR[order]
        rows = conn.execute(
            "SELECT data FROM wf_schedule_checks WHERE workflow=? AND entry=? AND skipped=1 "
            f"ORDER BY scheduled {direction} LIMIT ? OFFSET ?",
            (workflow_id, entry_id, limit, offset),
        )
        return tuple(load_json(ScheduleSkip, row[0]) for row in rows), total

    def get_run(self, tx: ReadTx, run_id: str) -> Run | None:
        row = read_conn(tx).execute("SELECT data FROM wf_runs WHERE id=?", (run_id,)).fetchone()
        return load_json(Run, row[0]) if row is not None else None

    def find_run_by_trigger(self, tx: ReadTx, workflow_id: str, entry_id: str, trigger_id: str) -> Run | None:
        row = (
            read_conn(tx)
            .execute(
                "SELECT data FROM wf_runs WHERE workflow=? AND entry=? AND trigger=?",
                (workflow_id, entry_id, trigger_id),
            )
            .fetchone()
        )
        return load_json(Run, row[0]) if row is not None else None

    def find_active_run_id(self, tx: ReadTx, workflow_id: str, entry_id: str) -> str | None:
        row = (
            read_conn(tx)
            .execute("SELECT id FROM wf_runs WHERE workflow=? AND entry=? AND active=1", (workflow_id, entry_id))
            .fetchone()
        )
        return str(row[0]) if row is not None else None

    def list_active_runs(
        self, tx: ReadTx, *, workflow_id: str | None = None, entry_id: str | None = None
    ) -> tuple[Run, ...]:
        conn = read_conn(tx)
        if workflow_id is None:
            rows = conn.execute("SELECT data FROM wf_runs WHERE active=1").fetchall()
        elif entry_id is None:
            rows = conn.execute("SELECT data FROM wf_runs WHERE workflow=? AND active=1", (workflow_id,)).fetchall()
        else:
            rows = conn.execute(
                "SELECT data FROM wf_runs WHERE workflow=? AND entry=? AND active=1",
                (workflow_id, entry_id),
            ).fetchall()
        return tuple(load_json(Run, row[0]) for row in rows)

    def insert_run(self, tx: WriteTx, run: Run, *, live_permitted: bool, simulated_permitted: bool) -> None:
        write_conn(tx).execute(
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
                canonical_json(run),
                int(run.details_pruned),
            ),
        )

    def list_prunable_runs(self, tx: ReadTx) -> tuple[Run, ...]:
        rows = (
            read_conn(tx)
            .execute("SELECT data FROM wf_runs WHERE active=0 AND details_pruned=0 ORDER BY rowid")
            .fetchall()
        )
        return tuple(load_json(Run, row[0]) for row in rows)

    def prune_run_members(
        self,
        tx: WriteTx,
        run: Run,
        *,
        protected_securities: frozenset[tuple[str, str]],
        pruned_at: datetime,
    ) -> int:
        conn = write_conn(tx)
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
            member = load_json(Member, raw)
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
            (canonical_json(updated), run.run_id),
        )
        return len(to_delete)

    def finish_run(self, tx: WriteTx, run: Run) -> None:
        write_conn(tx).execute(
            "UPDATE wf_runs SET data=?,active=0,details_pruned=? WHERE id=?",
            (canonical_json(run), int(run.details_pruned), run.run_id),
        )

    def revoke_entry_runs(
        self,
        tx: WriteTx,
        workflow_id: str,
        entry_id: str,
        *,
        environment: TradingEnvironment | None = None,
    ) -> frozenset[str]:
        if environment is None:
            rows = write_conn(tx).execute(
                "UPDATE wf_runs SET live_permitted=0,simulated_permitted=0 "
                "WHERE workflow=? AND entry=? AND (live_permitted=1 OR simulated_permitted=1) RETURNING id",
                (workflow_id, entry_id),
            )
        else:
            column = "live_permitted" if environment == "live" else "simulated_permitted"
            rows = write_conn(tx).execute(
                f"UPDATE wf_runs SET {column}=0 WHERE workflow=? AND entry=? AND {column}=1 RETURNING id",
                (workflow_id, entry_id),
            )
        return frozenset(str(run_id) for (run_id,) in rows)

    def revoke_workflow_runs(
        self, tx: WriteTx, workflow_id: str, *, environment: TradingEnvironment | None = None
    ) -> None:
        if environment is None:
            write_conn(tx).execute(
                "UPDATE wf_runs SET live_permitted=0,simulated_permitted=0 WHERE workflow=?",
                (workflow_id,),
            )
            return
        column = "live_permitted" if environment == "live" else "simulated_permitted"
        write_conn(tx).execute(f"UPDATE wf_runs SET {column}=0 WHERE workflow=?", (workflow_id,))

    def clear_all_runs_permitted(self, tx: WriteTx) -> None:
        write_conn(tx).execute("UPDATE wf_runs SET live_permitted=0,simulated_permitted=0")

    def get_submission_gate_state(self, tx: ReadTx, workflow_id: str, run_id: str) -> SubmissionGateState | None:
        row = (
            read_conn(tx)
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
        row = read_conn(tx).execute("SELECT active FROM wf_runs WHERE id=?", (run_id,)).fetchone()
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
        order: SortOrder = "desc",
        offset: int = 0,
        limit: int | None = 50,
    ) -> tuple[Run, ...]:
        conn = read_conn(tx)
        where_sql, args = self._runs_where(workflow_id=workflow_id, status=status)
        direction = _SQL_SORT_DIR[order]
        if limit is None:
            rows = conn.execute(f"SELECT data FROM wf_runs{where_sql} ORDER BY rowid {direction}", args)
        else:
            rows = conn.execute(
                f"SELECT data FROM wf_runs{where_sql} ORDER BY rowid {direction} LIMIT ? OFFSET ?",
                (*args, limit, offset),
            )
        return tuple(load_json(Run, row[0]) for row in rows)

    def list_runs_page(
        self,
        tx: ReadTx,
        *,
        workflow_id: str | None = None,
        status: str | None = None,
        order: SortOrder = "desc",
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[tuple[Run, ...], int]:
        conn = read_conn(tx)
        where_sql, args = self._runs_where(workflow_id=workflow_id, status=status)
        total = int(conn.execute(f"SELECT count(*) FROM wf_runs{where_sql}", args).fetchone()[0])
        return (
            self.list_runs_slice(tx, workflow_id=workflow_id, status=status, order=order, offset=offset, limit=limit),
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
            grouped[str(rid)].append(load_json(PortResult, data))
        return {rid: tuple(items) for rid, items in grouped.items()}

    def _hydrate_results(self, conn: Connection, raw_results: tuple[NodeResult, ...]) -> tuple[NodeResult, ...]:
        if not raw_results:
            return ()
        ports_by_result = self._load_ports_for_results(conn, tuple(item.result_id for item in raw_results))
        return tuple(replace(item, ports=ports_by_result.get(item.result_id, ())) for item in raw_results)

    def get_result(self, tx: ReadTx, result_id: str) -> NodeResult | None:
        conn = read_conn(tx)
        row = conn.execute("SELECT data FROM wf_results WHERE id=?", (result_id,)).fetchone()
        if row is None:
            return None
        return self._hydrate_results(conn, (load_json(NodeResult, row[0]),))[0]

    def get_node_result(self, tx: ReadTx, run_id: str, node_id: str) -> NodeResult | None:
        conn = read_conn(tx)
        row = conn.execute("SELECT data FROM wf_results WHERE run=? AND node=?", (run_id, node_id)).fetchone()
        if row is None:
            return None
        return self._hydrate_results(conn, (load_json(NodeResult, row[0]),))[0]

    def get_port_result(self, tx: ReadTx, run_id: str, node_id: str, port_id: str) -> PortResult | None:
        row = (
            read_conn(tx)
            .execute(
                "SELECT data FROM wf_port_results WHERE run=? AND node=? AND port=?",
                (run_id, node_id, port_id),
            )
            .fetchone()
        )
        return load_json(PortResult, row[0]) if row is not None else None

    def insert_result(self, tx: WriteTx, result: NodeResult) -> None:
        conn = write_conn(tx)
        conn.execute(
            "INSERT INTO wf_results VALUES (?,?,?,?)",
            (result.result_id, result.run_id, result.node_id, canonical_json(replace(result, ports=()))),
        )
        if result.ports:
            conn.executemany(
                "INSERT INTO wf_port_results VALUES (?,?,?,?,?)",
                (
                    (port.result_id, port.run_id, port.node_id, port.port_id, canonical_json(port))
                    for port in result.ports
                ),
            )

    def update_result(self, tx: WriteTx, result: NodeResult) -> None:
        conn = write_conn(tx)
        conn.execute(
            "UPDATE wf_results SET data=? WHERE id=?",
            (canonical_json(replace(result, ports=())), result.result_id),
        )
        if result.ports:
            conn.executemany(
                "INSERT INTO wf_port_results VALUES (?,?,?,?,?) "
                "ON CONFLICT(result,port) DO UPDATE SET data=excluded.data",
                (
                    (port.result_id, port.run_id, port.node_id, port.port_id, canonical_json(port))
                    for port in result.ports
                ),
            )

    def list_run_results(self, tx: ReadTx, run_id: str) -> tuple[NodeResult, ...]:
        conn = read_conn(tx)
        rows = conn.execute("SELECT data FROM wf_results WHERE run=? ORDER BY rowid", (run_id,)).fetchall()
        return self._hydrate_results(conn, tuple(load_json(NodeResult, row[0]) for row in rows))

    def list_results_page(
        self, tx: ReadTx, run_id: str, *, offset: int = 0, limit: int = 50
    ) -> tuple[tuple[NodeResult, ...], int]:
        conn = read_conn(tx)
        total = int(conn.execute("SELECT count(*) FROM wf_results WHERE run=?", (run_id,)).fetchone()[0])
        rows = conn.execute(
            "SELECT data FROM wf_results WHERE run=? ORDER BY rowid LIMIT ? OFFSET ?",
            (run_id, limit, offset),
        ).fetchall()
        return self._hydrate_results(conn, tuple(load_json(NodeResult, row[0]) for row in rows)), total

    def insert_members(
        self,
        tx: WriteTx,
        result_id: str,
        members: tuple[Member, ...],
        *,
        port_id: str = "",
        kind: MemberKind = "delivered",
    ) -> None:
        if not members:
            return
        write_conn(tx).executemany(
            "INSERT INTO wf_members VALUES (?,?,?,?,?)",
            ((result_id, port_id, kind, i, canonical_json(member)) for i, member in enumerate(members)),
        )

    def publish_node_result(
        self,
        tx: WriteTx,
        result: NodeResult,
        member_batches: tuple[PortMemberBatch, ...] = (),
        condition_history: tuple[ConditionHistoryRecord, ...] = (),
    ) -> None:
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
        rows = (
            read_conn(tx)
            .execute(
                "SELECT data FROM wf_condition_history WHERE workflow=? AND node=? AND port=? AND fingerprint=? AND trading_date=?",
                (workflow_id, node_id, port_id, fingerprint, trading_date.isoformat()),
            )
            .fetchall()
        )
        result: dict[tuple[str, Security], ConditionHistoryRecord] = {}
        for (raw,) in rows:
            rec = load_json(ConditionHistoryRecord, raw)
            result[(rec.unit_id, rec.security)] = rec
        return result

    def upsert_condition_history(
        self,
        tx: WriteTx,
        records: tuple[ConditionHistoryRecord, ...],
    ) -> None:
        if not records:
            return
        write_conn(tx).executemany(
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
                    canonical_json(rec),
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
        conn = write_conn(tx)
        rows = conn.execute(f"SELECT data FROM wf_condition_history{where}", tuple(params)).fetchall()
        updates: list[ConditionHistoryRecord] = []
        for (raw,) in rows:
            rec = load_json(ConditionHistoryRecord, raw)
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
        order: SortOrder = "asc",
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[tuple[Member, ...], int]:
        conn = read_conn(tx)
        total = int(
            conn.execute(
                "SELECT count(*) FROM wf_members WHERE result=? AND port=? AND kind=?",
                (result_id, port_id, kind),
            ).fetchone()[0]
        )
        direction = _SQL_SORT_DIR[order]
        rows = conn.execute(
            f"SELECT data FROM wf_members WHERE result=? AND port=? AND kind=? ORDER BY ordinal {direction} LIMIT ? OFFSET ?",
            (result_id, port_id, kind, limit, offset),
        )
        return tuple(load_json(Member, row[0]) for row in rows), total

    def list_all_run_member_entries(self, tx: ReadTx, run_id: str) -> tuple[RunMemberEntry, ...]:
        rows = (
            read_conn(tx)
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
                member=load_json(Member, raw),
            )
            for node_id, result_id, port_id, kind, raw in rows
        )

    def list_run_member_entries(
        self,
        tx: ReadTx,
        run_id: str,
        subject: Subject,
    ) -> tuple[RunMemberEntry, ...]:
        conn = read_conn(tx)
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
            member = load_json(Member, raw)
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
        rows = read_conn(tx).execute(
            "SELECT w.data, e.entry, e.paused, e.live_authorized, e.simulated_authorized, e.config "
            "FROM wf_entries e JOIN wf_workflows w ON w.id=e.workflow "
            "WHERE json_extract(w.data,'$.archived')=0 "
            "ORDER BY e.rowid"
        )
        found: list[EventEntryRecord] = []
        for wf_data, entry_id, paused, live_auth, sim_auth, cfg_raw in rows:
            cfg = load_json(TriggerNode, cfg_raw)
            if is_event_schedule(cfg.schedule):
                found.append(
                    EventEntryRecord(
                        load_json(Workflow, wf_data),
                        str(entry_id),
                        bool(paused),
                        bool(live_auth),
                        bool(sim_auth),
                        cfg,
                    )
                )
        return tuple(found)

    def get_entry_event(self, tx: ReadTx, workflow_id: str, entry_id: str, event_id: str) -> EntryEvent | None:
        row = (
            read_conn(tx)
            .execute(
                "SELECT data FROM wf_event_queue WHERE workflow=? AND entry=? AND event_id=?",
                (workflow_id, entry_id, event_id),
            )
            .fetchone()
        )
        return None if row is None else load_json(EntryEvent, row[0])

    def insert_entry_event(self, tx: WriteTx, event: EntryEvent) -> bool:
        cur = write_conn(tx).execute(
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
                canonical_json(event),
            ),
        )
        return cur.rowcount == 1

    def update_entry_event(self, tx: WriteTx, event: EntryEvent) -> None:
        write_conn(tx).execute(
            "UPDATE wf_event_queue SET status=?, expires_at=?, data=? WHERE workflow=? AND entry=? AND event_id=?",
            (
                event.status,
                event.expires_at.isoformat() if event.expires_at is not None else None,
                canonical_json(event),
                event.workflow_id,
                event.entry_id,
                event.event_id,
            ),
        )

    def record_event_dedup(
        self, tx: WriteTx, workflow_id: str, entry_id: str, event_id: str, at: datetime
    ) -> EntryEvent | None:
        existing = self.get_entry_event(tx, workflow_id, entry_id, event_id)
        if existing is None:
            return None
        updated = replace(existing, dedup_count=existing.dedup_count + 1, updated_at=at)
        self.update_entry_event(tx, updated)
        return updated

    def list_queued_events(self, tx: ReadTx) -> tuple[EntryEvent, ...]:
        rows = read_conn(tx).execute(
            "SELECT data FROM wf_event_queue WHERE status='queued' ORDER BY created_at ASC, rowid ASC"
        )
        return tuple(load_json(EntryEvent, row[0]) for row in rows)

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
        clauses = ["status='queued'"]
        params: list[object] = []
        if workflow_id is not None:
            clauses.append("workflow=?")
            params.append(workflow_id)
        if entry_id is not None:
            clauses.append("entry=?")
            params.append(entry_id)
        where = " AND ".join(clauses)
        conn = write_conn(tx)
        rows = conn.execute(f"SELECT data FROM wf_event_queue WHERE {where}", tuple(params)).fetchall()
        expired_count = 0
        for (raw,) in rows:
            evt = load_json(EntryEvent, raw)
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
        conn = read_conn(tx)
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
        return tuple(load_json(EntryEvent, row[0]) for row in rows), total

    def summarize_entry_events(self, tx: ReadTx, workflow_id: str, entry_id: str) -> tuple[int, int, EntryEvent | None]:
        conn = read_conn(tx)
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
        latest = None if latest_row is None else load_json(EntryEvent, latest_row[0])
        return queued, blocked, latest

    def count_recent_entry_events(self, tx: ReadTx, workflow_id: str, entry_id: str, since: datetime) -> int:
        row = (
            read_conn(tx)
            .execute(
                "SELECT COUNT(*) FROM wf_event_queue "
                "WHERE workflow=? AND entry=? AND status IN ('queued','dispatched') AND created_at>=?",
                (workflow_id, entry_id, since.isoformat()),
            )
            .fetchone()
        )
        return int(row[0]) if row is not None else 0

    def count_chain_events(self, tx: ReadTx, chain_id: str) -> int:
        row = (
            read_conn(tx)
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
        rows = (
            read_conn(tx)
            .execute(
                "SELECT data FROM wf_event_queue ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (limit,),
            )
            .fetchall()
        )
        return tuple(load_json(EntryEvent, row[0]) for row in rows)
