"""
工作流管理命令与历史读取；每个变更使用一个短事务。
"""

from dataclasses import replace
from typing import Literal

from contracts.common import Clock, EntryImpact, Page, PositionKey, Problem, Rejected
from contracts.data import MarketData, Sources
from contracts.execution import Execution
from contracts.formulas import Formulas
from contracts.ledger import Ledger
from contracts.runtime import ReadTx, UnitOfWork, WriteTx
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
    Workflow,
)
from scheduler.graph import Step, analyze, revision_impact, unit_ids, uses
from scheduler.schedules import next_slot
from scheduler.store import (
    WORKFLOW_SUMMARY_DATA,
    dump,
    identity,
    load,
    result_by_id,
    revision,
    run_by_id,
    workflow,
    workflow_summary,
)
from storage._legacy_bridge import legacy_read_conn, legacy_write_conn


def _expected(w: Workflow, rid: str) -> None:
    if w.revision_id != rid:
        raise Rejected(Problem("revision_conflict", "当前修订已改变，请重新载入", w.workflow_id, rid, w.revision_id))


def _named(name: str) -> str:
    if not name.strip():
        raise Rejected(Problem("invalid", "名称不能为空", field="name"))
    return name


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

    def _validate(self, tx: ReadTx, wid: str, g: Graph) -> tuple[Step, ...]:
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
        nodes = [
            (n.node_id, n.config.plugin_id, n.config.strategy_id)
            for n in graph.nodes
            if isinstance(n.config, SourceNode)
        ]
        if nodes:
            catalog = {(s.plugin_id, s.strategy_id) for s in self.sources.strategies()}
            for nid, plugin_id, strategy in nodes:
                if (plugin_id, strategy) not in catalog:
                    raise Rejected(Problem("invalid", "来源策略不在目录中", wid, node_id=nid, field="strategy_id"))

    def validate(self, wid: str, graph: Graph) -> None:
        """
        仅验证草稿，不改变当前修订。
        """
        self._validate_sources(wid, graph)
        with self.uow.read() as tx:
            workflow(tx, wid)
            self._validate(tx, wid, graph)

    def _new(self, tx: WriteTx, name: str, graph: Graph) -> Workflow:
        w = Workflow(identity(), _named(name), identity(), True, False, False)
        self._validate(tx, w.workflow_id, graph)
        conn = legacy_write_conn(tx)
        conn.execute("INSERT INTO wf_workflows VALUES (?,?,?)", (w.workflow_id, w.revision_id, dump(w)))
        conn.execute(
            "INSERT INTO wf_revisions VALUES (?,?,?)",
            (w.revision_id, w.workflow_id, dump(Revision(w.workflow_id, w.revision_id, graph))),
        )
        self._sync_entries(tx, w.workflow_id, graph)
        return w

    def _sync_entries(self, tx: WriteTx, wid: str, graph: Graph) -> None:
        conn = legacy_write_conn(tx)
        current = {row[0] for row in conn.execute("SELECT entry FROM wf_entries WHERE workflow=?", (wid,))}
        for node in graph.nodes:
            if isinstance(node.config, TriggerNode):
                conn.execute(
                    "INSERT INTO wf_entries (workflow,entry,name,paused,authorized,config) VALUES (?,?,?,1,0,?) "
                    "ON CONFLICT(workflow,entry) DO UPDATE SET name=excluded.name, config=excluded.config",
                    (wid, node.node_id, node.config.name, dump(node.config)),
                )
                current.discard(node.node_id)
        for entry_id in current:
            self._revoke_entry(tx, wid, entry_id, "入口已删除")
            self._interrupt(tx, wid, entry_id)
            conn.execute("DELETE FROM wf_entries WHERE workflow=? AND entry=?", (wid, entry_id))

    def list_entries(self, wid: str, offset: int = 0, limit: int = 50) -> Page[EntryOverview]:
        """
        分页查询当前入口状态和下一次自动调度，按创建顺序返回。
        """
        now = self.clock.now()
        with self.uow.read() as tx:
            conn = legacy_read_conn(tx)
            w = workflow(tx, wid)
            total = conn.execute("SELECT count(*) FROM wf_entries WHERE workflow=?", (wid,)).fetchone()[0]
            entries = []
            for eid, name, paused, authorized, config in conn.execute(
                "SELECT entry,name,paused,authorized,config FROM wf_entries WHERE workflow=? ORDER BY rowid LIMIT ? OFFSET ?",
                (wid, limit, offset),
            ):
                schedule = load(TriggerNode, config).schedule
                due, reason = (
                    (None, None) if w.paused or w.archived or paused else next_slot(schedule, now, self.market)
                )
                active = conn.execute(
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
                        skips.total,
                    )
                )
            return Page(tuple(entries), total, now)

    def _skips(self, tx: ReadTx, wid: str, eid: str, offset: int, limit: int) -> Page[ScheduleSkip]:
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

    def control_entry(self, wid: str, entry_id: str, action: Literal["pause", "resume"]) -> Entry:
        """
        暂停只中断该入口的活动轮次；重复请求只是再次写入相同状态。
        """
        with self.uow.write() as tx:
            conn = legacy_write_conn(tx)
            if workflow(tx, wid).archived:
                raise Rejected(Problem("paused", "归档图须先恢复", wid, entry_id=entry_id))
            row = conn.execute(
                "SELECT name,authorized FROM wf_entries WHERE workflow=? AND entry=?", (wid, entry_id)
            ).fetchone()
            if row is None:
                raise Rejected(Problem("not_found", "未找到入口", wid, entry_id=entry_id))
            paused = action == "pause"
            conn.execute("UPDATE wf_entries SET paused=? WHERE workflow=? AND entry=?", (paused, wid, entry_id))
            if paused:
                self._revoke_entry(tx, wid, entry_id, "入口已暂停")
                self._interrupt(tx, wid, entry_id)
            return Entry(entry_id, row[0], paused, bool(row[1]))

    def authorize_entry(self, wid: str, entry_id: str, authorized: bool) -> Entry:
        """
        修改入口提交许可，保持计算控制状态。
        """
        with self.uow.write() as tx:
            conn = legacy_write_conn(tx)
            if workflow(tx, wid).archived:
                raise Rejected(Problem("paused", "归档图须先恢复", wid, entry_id=entry_id))
            row = conn.execute(
                "SELECT name,paused FROM wf_entries WHERE workflow=? AND entry=?", (wid, entry_id)
            ).fetchone()
            if row is None:
                raise Rejected(Problem("not_found", "未找到入口", wid, entry_id=entry_id))
            conn.execute("UPDATE wf_entries SET authorized=? WHERE workflow=? AND entry=?", (authorized, wid, entry_id))
            if not authorized:
                self._revoke_entry(tx, wid, entry_id, "入口禁止提交")
            return Entry(entry_id, row[0], bool(row[1]), authorized)

    def create(self, name: str) -> Workflow:
        """
        新图从空修订开始，暂停且不授权。
        """
        with self.uow.write() as tx:
            return self._new(tx, name, Graph((), ()))

    def copy(self, wid: str, name: str) -> Workflow:
        """
        复制当前修订，不继承许可、运行或历史。
        """
        with self.uow.write() as tx:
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

    def save(self, wid: str, expected_revision_id: str, graph: Graph) -> SavedRevision:
        """
        事务内检查预期修订、引用及完整图；保存不影响已开始的轮次。
        """
        # 来源目录需要外部读取，先在事务外检查；写入时仍重验预期修订。
        with self.uow.read() as tx:
            _expected(workflow(tx, wid), expected_revision_id)
        self._validate_sources(wid, graph)
        with self.uow.write() as tx:
            conn = legacy_write_conn(tx)
            w = workflow(tx, wid)
            _expected(w, expected_revision_id)
            if w.archived:
                raise Rejected(Problem("paused", "归档图不可修改"))
            steps = self._validate(tx, wid, graph)
            impact = revision_impact(w, revision(tx, wid, expected_revision_id).graph, graph, steps)
            self._sync_entries(tx, wid, graph)
            r = Revision(wid, identity(), graph)
            conn.execute("INSERT INTO wf_revisions VALUES (?,?,?)", (r.revision_id, wid, dump(r)))
            conn.execute(
                "UPDATE wf_workflows SET revision=?,data=? WHERE id=?",
                (r.revision_id, dump(replace(w, revision_id=r.revision_id)), wid),
            )
            return SavedRevision(wid, r.revision_id, graph, impact)

    def preview_impact(self, wid: str, expected_revision_id: str, graph: Graph) -> tuple[EntryImpact, ...]:
        """
        与编辑器底稿比较入口覆盖，不发起外部读取或写入修订。
        """
        with self.uow.read() as tx:
            w = workflow(tx, wid)
            _expected(w, expected_revision_id)
            return revision_impact(w, revision(tx, wid, expected_revision_id).graph, graph, analyze(graph))

    def _active(self, tx: ReadTx, wid: str) -> Workflow:
        w = workflow(tx, wid)
        if w.archived:
            raise Rejected(Problem("paused", "归档图须先恢复"))
        return w

    def rename(self, wid: str, name: str) -> Workflow:
        """
        改名不影响轮次、暂停或提交许可。
        """
        with self.uow.write() as tx:
            w = replace(self._active(tx, wid), name=_named(name))
            legacy_write_conn(tx).execute("UPDATE wf_workflows SET data=? WHERE id=?", (dump(w), wid))
            return workflow_summary(tx, wid)

    def authorize(self, wid: str, authorized: bool) -> Workflow:
        """
        批量设置当前所有入口的提交许可；禁止时同事务失效未发送计划，允许时不恢复旧轮。
        """
        with self.uow.write() as tx:
            conn = legacy_write_conn(tx)
            self._active(tx, wid)
            conn.execute("UPDATE wf_entries SET authorized=? WHERE workflow=?", (authorized, wid))
            if not authorized:
                self.execution.invalidate_unsent(tx, wid, "整图禁止提交")
                conn.execute("UPDATE wf_runs SET permitted=0 WHERE workflow=?", (wid,))
            return workflow_summary(tx, wid)

    def control(self, wid: str, action: Literal["pause", "resume", "archive", "restore"]) -> Workflow:
        """
        更改运行控制状态；暂停或归档的中断、许可撤回与未发计划失效在同一事务内。
        """
        with self.uow.write() as tx:
            conn = legacy_write_conn(tx)
            w = workflow(tx, wid)
            if action == "restore":
                if not w.archived:
                    raise Rejected(Problem("busy", "图未归档"))
                self._validate(tx, wid, revision(tx, wid, w.revision_id).graph)
                w = replace(w, archived=False, paused=True, authorized=False)
                conn.execute("UPDATE wf_entries SET paused=1,authorized=0 WHERE workflow=?", (wid,))
            elif action == "resume":
                w = replace(self._active(tx, wid), paused=False)
            else:
                if action == "pause":
                    w = replace(self._active(tx, wid), paused=True)
                else:
                    w = replace(w, paused=True, archived=True, authorized=False)
                    conn.execute("UPDATE wf_entries SET authorized=0 WHERE workflow=?", (wid,))
                self.execution.invalidate_unsent(tx, wid, {"archive": "归档", "pause": "暂停"}[action])
                conn.execute("UPDATE wf_runs SET permitted=0 WHERE workflow=?", (wid,))
                self._interrupt(tx, wid)
            conn.execute("UPDATE wf_workflows SET data=? WHERE id=?", (dump(w), wid))
            return workflow_summary(tx, wid)

    def _revoke_entry(self, tx: WriteTx, wid: str, entry_id: str, reason: str) -> None:
        # 已完成计算的轮次也可能还有待确认计划。按原轮身份失效，保留同图其他入口。
        withdrawn = legacy_write_conn(tx).execute(
            "UPDATE wf_runs SET permitted=0 WHERE workflow=? AND entry=? AND permitted=1 RETURNING id",
            (wid, entry_id),
        )
        run_ids = frozenset(rid for (rid,) in withdrawn)
        if run_ids:
            self.execution.invalidate_unsent(tx, wid, reason, run_ids=run_ids)

    def _interrupt(self, tx: WriteTx, wid: str, entry_id: str | None = None) -> None:
        conn = legacy_write_conn(tx)
        sql = "SELECT data FROM wf_runs WHERE workflow=? AND active=1"
        rows = conn.execute(sql, (wid,)) if entry_id is None else conn.execute(sql + " AND entry=?", (wid, entry_id))
        for (data,) in rows.fetchall():
            r = load(Run, data)
            self._end(tx, r, "interrupted")

    def _end(
        self, tx: WriteTx, r: Run, status: Literal["interrupted", "timed_out", "failed", "succeeded", "partial"]
    ) -> None:
        conn = legacy_write_conn(tx)
        for (data,) in conn.execute("SELECT data FROM wf_results WHERE run=?", (r.run_id,)).fetchall():
            result = load(NodeResult, data)
            if result.status in ("waiting", "running") and status in ("interrupted", "timed_out", "failed"):
                problem = result.problem
                if status == "timed_out":
                    problem = Problem("timeout", "已到本轮最长运行期限", r.workflow_id, node_id=result.node_id)
                conn.execute(
                    "UPDATE wf_results SET data=? WHERE id=?",
                    (dump(replace(result, status=status, problem=problem)), result.result_id),
                )
        conn.execute(
            "UPDATE wf_runs SET data=?,active=0 WHERE id=?",
            (dump(replace(r, status=status, ended_at=self.clock.now())), r.run_id),
        )

    def get_workflow(self, wid: str) -> Workflow:
        """
        返回当前工作流及控制状态。
        """
        with self.uow.read() as tx:
            return workflow_summary(tx, wid)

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
        self, tx: ReadTx, model: type[T], source: str, args: tuple, order: str, offset: int, limit: int
    ) -> Page[T]:
        conn = legacy_read_conn(tx)
        total = conn.execute(f"SELECT count(*) FROM {source}", args).fetchone()[0]
        rows = conn.execute(f"SELECT data FROM {source} ORDER BY {order} LIMIT ? OFFSET ?", (*args, limit, offset))
        return Page(tuple(load(model, row[0]) for row in rows), total, self.clock.now())

    def workflows_in_tx(self, tx: ReadTx, *, offset: int = 0, limit: int = 50) -> tuple[Workflow, ...]:
        """
        在已有只读事务内按创建顺序读取工作流列表。
        """
        rows = legacy_read_conn(tx).execute(
            f"SELECT {WORKFLOW_SUMMARY_DATA} FROM wf_workflows w ORDER BY w.rowid LIMIT ? OFFSET ?",
            (limit, offset),
        )
        return tuple(load(Workflow, row[0]) for row in rows)

    def runs_in_tx(self, tx: ReadTx, *, status: str | None = None, offset: int = 0, limit: int = 50) -> tuple[Run, ...]:
        """
        在已有只读事务内按接纳倒序读取全部工作流的轮次列表。
        """
        conn = legacy_read_conn(tx)
        if status is None:
            rows = conn.execute("SELECT data FROM wf_runs ORDER BY rowid DESC LIMIT ? OFFSET ?", (limit, offset))
        else:
            rows = conn.execute(
                "SELECT data FROM wf_runs WHERE json_extract(data,'$.status')=? ORDER BY rowid DESC LIMIT ? OFFSET ?",
                (status, limit, offset),
            )
        return tuple(load(Run, row[0]) for row in rows)

    def list_workflows(self, offset: int = 0, limit: int = 50) -> Page[Workflow]:
        """
        分页列出工作流，包含可恢复的归档图。
        """
        with self.uow.read() as tx:
            total = legacy_read_conn(tx).execute("SELECT count(*) FROM wf_workflows").fetchone()[0]
            return Page(self.workflows_in_tx(tx, offset=offset, limit=limit), total, self.clock.now())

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
        if all(m.name for m in page.items):
            return page
        enriched = []
        for m in page.items:
            sec = m.subject.security if isinstance(m.subject, PositionKey) else m.subject
            enriched.append(m if m.name else replace(m, name=self.market.cached_name(sec)))
        return replace(page, items=tuple(enriched))
