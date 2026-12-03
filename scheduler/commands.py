"""
工作流管理命令与历史读取；所有变更（包括幂等回执）使用一个短事务。
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from sqlite3 import Connection
from typing import Literal

from contracts.common import Clock, EntryImpact, Page, PositionKey, Problem, Rejected
from contracts.data import MarketData, Sources
from contracts.execution import Execution
from contracts.formulas import Formulas
from contracts.ledger import Ledger
from contracts.runtime import UnitOfWork
from contracts.workflows import (
    Entry,
    EntryOverview,
    Graph,
    Member,
    NodeResult,
    Revision,
    Run,
    SavedRevision,
    ScheduleSkip,
    SourceNode,
    TriggerNode,
    UncheckedRange,
    Workflow,
)
from scheduler.graph import Step, analyze, revision_impact, unit_ids, uses
from scheduler.schedules import BEIJING, next_slot
from scheduler.store import dump, identity, load, result_by_id, revision, run_by_id, workflow


def _expected(w: Workflow, rid: str) -> None:
    if w.revision_id != rid:
        raise Rejected(Problem("revision_conflict", "当前修订已改变，请重新载入", w.workflow_id, rid, w.revision_id))


class WorkflowCommands:
    """
    使用注入的业务服务和时钟；构造不启动线程、不创建表、不触及真实连接。
    """

    def __init__(
        self,
        uow: UnitOfWork,
        sources: Sources,
        market: MarketData,
        formulas: Formulas,
        ledger: Ledger,
        execution: Execution,
        clock: Clock,
    ) -> None:
        self.uow = uow
        self.sources = sources
        self.market = market
        self.formulas = formulas
        self.ledger = ledger
        self.execution = execution
        self.clock = clock

    def _command[T](
        self, op: str, target: str, key: str, body: object, model: type[T], apply: Callable[[Connection], T]
    ) -> T:
        if not key.strip():
            raise Rejected(Problem("invalid", "请求身份不能为空"))
        with self.uow.write() as tx:
            row = tx.execute(
                "SELECT request,response FROM wf_commands WHERE operation=? AND target=? AND key=?", (op, target, key)
            ).fetchone()
            if row:
                try:
                    matches = row[0] == dump(body)
                except ValueError:
                    matches = False
                if not matches:
                    raise Rejected(Problem("busy", "同一请求身份不能更改内容"))
                return load(model, row[1])
            result = apply(tx)
            tx.execute("INSERT INTO wf_commands VALUES (?,?,?,?,?)", (op, target, key, dump(body), dump(result)))
            return result

    def _validate(self, tx: Connection, wid: str, g: Graph) -> tuple[Step, ...]:
        steps = analyze(g)
        for step in steps:
            n = step.node
            ids = unit_ids(n.config)
            if ids and {u.unit_id for u in self.ledger.units(tx, ids) if not u.archived} != set(ids):
                raise Rejected(Problem("invalid", "交易单元不存在或已归档", wid, node_id=n.node_id, field="unit_ids"))
            for u in uses(n.config):
                try:
                    self.formulas.validate_use(tx, u, step.context)
                except Rejected as exc:
                    raise Rejected(replace(exc.problem, workflow_id=wid, node_id=n.node_id)) from exc
        return steps

    def _validate_sources(self, wid: str, graph: Graph) -> None:
        nodes = [(n.node_id, n.config.strategy_id) for n in graph.nodes if isinstance(n.config, SourceNode)]
        if nodes:
            catalog = {s.strategy_id for s in self.sources.strategies(self.clock.now() + timedelta(seconds=5))}
            for nid, strategy in nodes:
                if strategy not in catalog:
                    raise Rejected(Problem("invalid", "来源策略不在目录中", wid, node_id=nid, field="strategy_id"))

    def validate(self, wid: str, graph: Graph) -> None:
        """
        仅验证草稿，不改变当前修订。
        """
        self._validate_sources(wid, graph)
        with self.uow.read() as tx:
            workflow(tx, wid)
            self._validate(tx, wid, graph)

    def _new(self, tx: Connection, name: str, graph: Graph) -> Workflow:
        if not name.strip():
            raise Rejected(Problem("invalid", "名称不能为空", field="name"))
        w = Workflow(identity(), name, identity(), True, False, False)
        self._validate(tx, w.workflow_id, graph)
        tx.execute("INSERT INTO wf_workflows VALUES (?,?,?)", (w.workflow_id, w.revision_id, dump(w)))
        tx.execute(
            "INSERT INTO wf_revisions VALUES (?,?,?)",
            (w.revision_id, w.workflow_id, dump(Revision(w.workflow_id, w.revision_id, graph))),
        )
        self._sync_entries(tx, w.workflow_id, graph)
        return w

    def _sync_entries(self, tx: Connection, wid: str, graph: Graph) -> None:
        current = {row[0] for row in tx.execute("SELECT entry FROM wf_entries WHERE workflow=?", (wid,))}
        for node in graph.nodes:
            if isinstance(node.config, TriggerNode):
                tx.execute(
                    "INSERT INTO wf_entries (workflow,entry,name,paused,authorized,config,eligible_after) "
                    "VALUES (?,?,?,1,0,?,?) ON CONFLICT(workflow,entry) DO UPDATE SET "
                    "name=excluded.name, config=excluded.config, eligible_after=CASE "
                    "WHEN json_extract(excluded.config,'$.schedule')=json_extract(wf_entries.config,'$.schedule') "
                    "THEN wf_entries.eligible_after ELSE excluded.eligible_after END",
                    (
                        wid,
                        node.node_id,
                        node.config.name,
                        dump(node.config),
                        self.clock.now().astimezone(BEIJING).isoformat(),
                    ),
                )
                current.discard(node.node_id)
        for entry_id in current:
            self._revoke_entry(tx, wid, entry_id, "入口已删除")
            self._interrupt(tx, wid, entry_id)
            tx.execute("DELETE FROM wf_entries WHERE workflow=? AND entry=?", (wid, entry_id))

    def list_entries(self, wid: str, offset: int = 0, limit: int = 50) -> Page[EntryOverview]:
        """
        分页查询当前入口状态和下一次自动调度，按创建顺序返回。
        """
        if offset < 0 or limit <= 0:
            raise Rejected(Problem("invalid", "分页范围无效"))
        now = self.clock.now()
        with self.uow.read() as tx:
            w = workflow(tx, wid)
            checkpoint = tx.execute("SELECT last_unchecked FROM wf_scheduler_clock WHERE id=1").fetchone()
            gap = load(UncheckedRange, checkpoint[0]) if checkpoint and checkpoint[0] else None
            total = tx.execute("SELECT count(*) FROM wf_entries WHERE workflow=?", (wid,)).fetchone()[0]
            entries = []
            for eid, name, paused, authorized, config in tx.execute(
                "SELECT entry,name,paused,authorized,config FROM wf_entries WHERE workflow=? ORDER BY rowid LIMIT ? OFFSET ?",
                (wid, limit, offset),
            ):
                schedule = load(TriggerNode, config).schedule
                due, reason = (
                    (None, None) if w.paused or w.archived or paused else next_slot(schedule, now, self.market)
                )
                active = tx.execute(
                    "SELECT id FROM wf_runs WHERE workflow=? AND entry=? AND active=1", (wid, eid)
                ).fetchone()
                skips = self._skips(tx, wid, eid, 0, 1)
                entries.append(
                    EntryOverview(
                        eid,
                        name,
                        bool(paused),
                        bool(authorized),
                        schedule,
                        due,
                        reason,
                        active[0] if active else None,
                        next(iter(skips.items), None),
                        gap,
                        skips.total,
                    )
                )
            return Page(tuple(entries), total, now)

    def _skips(self, tx: Connection, wid: str, eid: str, offset: int, limit: int) -> Page[ScheduleSkip]:
        return self._page(
            tx,
            ScheduleSkip,
            "wf_schedule_checks WHERE workflow=? AND entry=? AND skipped=1",
            (wid, eid),
            "scheduled DESC",
            offset,
            limit,
        )

    def list_skips(self, wid: str, eid: str, offset: int, limit: int) -> Page[ScheduleSkip]:
        """
        分页查询该稳定入口的实际跳过记录，最新的在前。
        """
        with self.uow.read() as tx:
            workflow(tx, wid)
            return self._skips(tx, wid, eid, offset, limit)

    def control_entry(self, wid: str, entry_id: str, action: Literal["pause", "resume"], key: str) -> Entry:
        """
        暂停只中断该入口的活动轮次，重放命令返回原回执。
        """

        def apply(tx: Connection) -> Entry:
            if workflow(tx, wid).archived:
                raise Rejected(Problem("paused", "归档图须先恢复", wid, entry_id=entry_id))
            row = tx.execute(
                "SELECT name,authorized FROM wf_entries WHERE workflow=? AND entry=?", (wid, entry_id)
            ).fetchone()
            if row is None:
                raise Rejected(Problem("not_found", "未找到入口", wid, entry_id=entry_id))
            paused = action == "pause"
            tx.execute(
                "UPDATE wf_entries SET paused=?,eligible_after=? WHERE workflow=? AND entry=? AND paused!=?",
                (paused, self.clock.now().astimezone(BEIJING).isoformat(), wid, entry_id, paused),
            )
            if paused:
                self._revoke_entry(tx, wid, entry_id, "入口已暂停")
                self._interrupt(tx, wid, entry_id)
            return Entry(entry_id, row[0], paused, bool(row[1]))

        return self._command(f"entry-{action}", dump((wid, entry_id)), key, None, Entry, apply)

    def authorize_entry(self, wid: str, entry_id: str, authorized: bool, key: str) -> Entry:
        """
        修改入口提交许可，保持计算控制状态；重复请求返回原回执。
        """

        def apply(tx: Connection) -> Entry:
            if workflow(tx, wid).archived:
                raise Rejected(Problem("paused", "归档图须先恢复", wid, entry_id=entry_id))
            row = tx.execute(
                "SELECT name,paused FROM wf_entries WHERE workflow=? AND entry=?", (wid, entry_id)
            ).fetchone()
            if row is None:
                raise Rejected(Problem("not_found", "未找到入口", wid, entry_id=entry_id))
            tx.execute("UPDATE wf_entries SET authorized=? WHERE workflow=? AND entry=?", (authorized, wid, entry_id))
            if not authorized:
                self._revoke_entry(tx, wid, entry_id, "入口已撤销提交授权")
            return Entry(entry_id, row[0], bool(row[1]), authorized)

        return self._command("entry-authorization", dump((wid, entry_id)), key, authorized, Entry, apply)

    def create(self, name: str, key: str) -> Workflow:
        """
        新图从空修订开始，暂停且不授权。
        """
        return self._command("create", "", key, name, Workflow, lambda tx: self._new(tx, name, Graph((), ())))

    def copy(self, wid: str, name: str, key: str) -> Workflow:
        """
        复制当前修订，不继承许可、运行或历史。
        """

        def apply(tx: Connection) -> Workflow:
            graph = revision(tx, wid, workflow(tx, wid).revision_id).graph
            entries = {n.node_id: identity() for n in graph.nodes if isinstance(n.config, TriggerNode)}
            copied = Graph(
                tuple(replace(n, node_id=entries[n.node_id]) if n.node_id in entries else n for n in graph.nodes),
                tuple(
                    replace(e, source_node_id=entries[e.source_node_id]) if e.kind == "start" else e
                    for e in graph.edges
                ),
            )
            return self._new(tx, name, copied)

        return self._command("copy", wid, key, name, Workflow, apply)

    def save(self, wid: str, expected_revision_id: str, graph: Graph, key: str) -> SavedRevision:
        """
        事务内检查预期修订、引用及完整图；保存不影响已开始的轮次。
        """

        # 回执不依赖目录持续可用。新命令先在事务外取目录；写入时仍重验回执和预期修订。
        with self.uow.read() as tx:
            replay = tx.execute(
                "SELECT 1 FROM wf_commands WHERE operation='save' AND target=? AND key=?", (wid, key)
            ).fetchone()
            if not replay:
                _expected(workflow(tx, wid), expected_revision_id)
        if not replay:
            self._validate_sources(wid, graph)

        def apply(tx: Connection) -> SavedRevision:
            w = workflow(tx, wid)
            _expected(w, expected_revision_id)
            if w.archived:
                raise Rejected(Problem("paused", "归档图不可修改"))
            steps = self._validate(tx, wid, graph)
            impact = revision_impact(w, revision(tx, wid, expected_revision_id).graph, graph, steps)
            self._sync_entries(tx, wid, graph)
            r = Revision(wid, identity(), graph)
            tx.execute("INSERT INTO wf_revisions VALUES (?,?,?)", (r.revision_id, wid, dump(r)))
            tx.execute(
                "UPDATE wf_workflows SET revision=?,data=? WHERE id=?",
                (r.revision_id, dump(replace(w, revision_id=r.revision_id)), wid),
            )
            return SavedRevision(wid, r.revision_id, graph, impact)

        return self._command("save", wid, key, (expected_revision_id, graph), SavedRevision, apply)

    def preview_impact(self, wid: str, expected_revision_id: str, graph: Graph) -> tuple[EntryImpact, ...]:
        """
        与编辑器底稿比较入口覆盖，不发起外部读取或写入修订。
        """
        with self.uow.read() as tx:
            w = workflow(tx, wid)
            _expected(w, expected_revision_id)
            return revision_impact(w, revision(tx, wid, expected_revision_id).graph, graph, analyze(graph))

    def control(
        self,
        wid: str,
        action: Literal["rename", "pause", "resume", "archive", "restore", "authorization"],
        key: str,
        value: str | bool | None = None,
    ) -> Workflow:
        """
        更改控制状态；中断或关闭许可与未发计划失效在同一事务内。
        """

        def apply(tx: Connection) -> Workflow:
            w = workflow(tx, wid)
            if w.archived and action not in ("restore", "archive"):
                raise Rejected(Problem("paused", "归档图须先恢复"))
            if action == "rename":
                if not isinstance(value, str) or not value.strip():
                    raise Rejected(Problem("invalid", "名称不能为空"))
                w = replace(w, name=value)
            elif action == "resume":
                if w.paused:
                    tx.execute(
                        "UPDATE wf_entries SET eligible_after=? WHERE workflow=?",
                        (self.clock.now().astimezone(BEIJING).isoformat(), wid),
                    )
                w = replace(w, paused=False)
            elif action == "restore":
                if not w.archived:
                    raise Rejected(Problem("busy", "图未归档"))
                self._validate(tx, wid, revision(tx, wid, w.revision_id).graph)
                w = replace(w, archived=False, paused=True, authorized=False)
                tx.execute("UPDATE wf_entries SET paused=1,authorized=0 WHERE workflow=?", (wid,))
            elif action == "authorization":
                if not isinstance(value, bool):
                    raise Rejected(Problem("invalid", "须明确提交许可"))
                w = replace(w, authorized=value)
            elif action in ("archive", "pause"):
                w = replace(
                    w,
                    paused=True,
                    archived=action == "archive",
                    authorized=False if action == "archive" else w.authorized,
                )
            if action in ("archive", "pause") or action == "authorization" and not value:
                self.execution.invalidate_unsent(
                    tx, wid, {"archive": "归档", "pause": "暂停", "authorization": "关闭授权"}[action]
                )
                tx.execute("UPDATE wf_runs SET permitted=0 WHERE workflow=?", (wid,))
            if action in ("pause", "archive"):
                self._interrupt(tx, wid)
            tx.execute("UPDATE wf_workflows SET data=? WHERE id=?", (dump(w), wid))
            return w

        return self._command(action, wid, key, value, Workflow, apply)

    def _revoke_entry(self, tx: Connection, wid: str, entry_id: str, reason: str) -> None:
        # 已完成计算的轮次也可能还有待确认计划。按原轮身份失效，保留同图其他入口。
        withdrawn = tx.execute(
            "UPDATE wf_runs SET permitted=0 WHERE workflow=? AND entry=? AND permitted=1 RETURNING id",
            (wid, entry_id),
        )
        run_ids = frozenset(rid for (rid,) in withdrawn)
        if run_ids:
            self.execution.invalidate_unsent(tx, wid, reason, run_ids=run_ids)

    def _interrupt(self, tx: Connection, wid: str, entry_id: str | None = None) -> None:
        sql = "SELECT data FROM wf_runs WHERE workflow=? AND active=1"
        rows = tx.execute(sql, (wid,)) if entry_id is None else tx.execute(sql + " AND entry=?", (wid, entry_id))
        for (data,) in rows.fetchall():
            r = load(Run, data)
            self._end(tx, r, "interrupted")

    def _end(
        self, tx: Connection, r: Run, status: Literal["interrupted", "timed_out", "failed", "succeeded", "partial"]
    ) -> None:
        for (data,) in tx.execute("SELECT data FROM wf_results WHERE run=?", (r.run_id,)).fetchall():
            result = load(NodeResult, data)
            if result.status in ("waiting", "running") and status in ("interrupted", "timed_out", "failed"):
                problem = result.problem
                if status == "timed_out":
                    problem = Problem("timeout", "已到本轮最长运行期限", r.workflow_id, node_id=result.node_id)
                tx.execute(
                    "UPDATE wf_results SET data=? WHERE id=?",
                    (dump(replace(result, status=status, problem=problem)), result.result_id),
                )
        tx.execute(
            "UPDATE wf_runs SET data=?,active=0 WHERE id=?",
            (dump(replace(r, status=status, ended_at=self.clock.now())), r.run_id),
        )

    def get_workflow(self, wid: str) -> Workflow:
        """
        返回当前工作流及控制状态。
        """
        with self.uow.read() as tx:
            return workflow(tx, wid)

    def get_revision(self, wid: str, rid: str) -> Revision:
        """
        读取指定整图修订。
        """
        with self.uow.read() as tx:
            return revision(tx, wid, rid)

    def get_run(self, rid: str) -> Run:
        """
        返回轮次状态和原始期限。
        """
        with self.uow.read() as tx:
            return run_by_id(tx, rid)

    def _page[T](
        self, tx: Connection, model: type[T], source: str, args: tuple, order: str, offset: int, limit: int
    ) -> Page[T]:
        if offset < 0 or limit <= 0:
            raise Rejected(Problem("invalid", "分页范围无效"))
        total = tx.execute(f"SELECT count(*) FROM {source}", args).fetchone()[0]
        rows = tx.execute(f"SELECT data FROM {source} ORDER BY {order} LIMIT ? OFFSET ?", (*args, limit, offset))
        return Page(tuple(load(model, row[0]) for row in rows), total, self.clock.now())

    def list_workflows(self, offset: int = 0, limit: int = 50) -> Page[Workflow]:
        """
        分页列出工作流，包含可恢复的归档图。
        """
        with self.uow.read() as tx:
            return self._page(tx, Workflow, "wf_workflows", (), "rowid", offset, limit)

    def list_runs(self, wid: str, offset: int = 0, limit: int = 50) -> Page[Run]:
        """
        列出指定图的历史，最近接纳的轮次在前。
        """
        with self.uow.read() as tx:
            workflow(tx, wid)
            return self._page(tx, Run, "wf_runs WHERE workflow=?", (wid,), "rowid DESC", offset, limit)

    def list_all_runs(self, status: str | None = None, offset: int = 0, limit: int = 50) -> Page[Run]:
        """
        跨全部工作流列出轮次，最近接纳的在前；供首屏汇总失败、超时等待处理轮次。

        :param status: 仅返回该状态的轮次；为空返回全部状态。
        :return: 过滤后分页，total 为过滤后总数。
        """
        with self.uow.read() as tx:
            if status is None:
                return self._page(tx, Run, "wf_runs", (), "rowid DESC", offset, limit)
            return self._page(
                tx, Run, "wf_runs WHERE json_extract(data,'$.status')=?", (status,), "rowid DESC", offset, limit
            )

    def results(self, rid: str, offset: int = 0, limit: int = 50) -> Page[NodeResult]:
        """
        返回轮次节点结果，包括等待与失败节点。
        """
        with self.uow.read() as tx:
            run_by_id(tx, rid)
            return self._page(tx, NodeResult, "wf_results WHERE run=?", (rid,), "rowid", offset, limit)

    def members(
        self, result_id: str, offset: int = 0, limit: int = 50, *, rejected: bool = False, skipped: bool = False
    ) -> Page[Member]:
        """
        分别读取有效、未通过或不可计算成员的持久化分页，不重新抓取或计算。
        """
        with self.uow.read() as tx:
            state = result_by_id(tx, result_id)
            if rejected and skipped:
                raise Rejected(Problem("invalid", "不可同时选择未通过和不可计算成员"))
            # 同次发布依次存输出、未通过、不可计算，各自保持原顺序。
            start = state.total + state.rejected_total if skipped else state.total if rejected else 0
            count = state.skipped_total if skipped else state.rejected_total if rejected else state.total
            page = self._page(
                tx,
                Member,
                "wf_members WHERE result=? AND ordinal>=? AND ordinal<?",
                (result_id, start, start + count),
                "ordinal",
                offset,
                limit,
            )
            lookup = getattr(self.market, "cached_name", None)
            if not callable(lookup) or all(m.name for m in page.items):
                return page
            enriched = []
            for m in page.items:
                if m.name:
                    enriched.append(m)
                else:
                    sec = m.subject.security if isinstance(m.subject, PositionKey) else m.subject
                    resolved = lookup(sec)
                    enriched.append(replace(m, name=resolved) if isinstance(resolved, str) and resolved else m)
            return replace(page, items=tuple(enriched))
