"""
工作流管理命令与历史读取；所有变更（包括幂等回执）使用一个短事务。
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from sqlite3 import Connection
from typing import Literal

from contracts.common import Clock, Page, PositionKey, Problem, Rejected
from contracts.data import MarketData, Sources
from contracts.execution import Execution
from contracts.formulas import Formulas
from contracts.ledger import Ledger
from contracts.runtime import UnitOfWork
from contracts.workflows import (
    Graph,
    GraphSummary,
    Member,
    NodeResult,
    Revision,
    Run,
    SourceNode,
    TriggerControl,
    TriggerNode,
    Workflow,
)
from scheduler.graph import analyze, summary, unit_ids, uses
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

    def _validate(self, tx: Connection, wid: str, g: Graph) -> None:
        for step in analyze(g):
            n = step.node
            ids = unit_ids(n.config)
            if ids and {u.unit_id for u in self.ledger.units(tx, ids) if not u.archived} != set(ids):
                raise Rejected(Problem("invalid", "交易单元不存在或已归档", wid, node_id=n.node_id, field="unit_ids"))
            for u in uses(n.config):
                try:
                    self.formulas.validate_use(tx, u, step.context)
                except Rejected as exc:
                    raise Rejected(replace(exc.problem, workflow_id=wid, node_id=n.node_id)) from exc

    def _validate_sources(self, wid: str, graph: Graph) -> None:
        nodes = [(n.node_id, n.config.strategy_id) for n in graph.nodes if isinstance(n.config, SourceNode)]
        if nodes:
            catalog = {s.strategy_id for s in self.sources.strategies(self.clock.now() + timedelta(seconds=5))}
            for nid, strategy in nodes:
                if strategy not in catalog:
                    raise Rejected(Problem("invalid", "来源策略不在目录中", wid, node_id=nid, field="strategy_id"))

    def validate(self, wid: str, graph: Graph) -> GraphSummary:
        """
        仅验证草稿，不改变当前修订。
        """
        self._validate_sources(wid, graph)
        with self.uow.read() as tx:
            workflow(tx, wid)
            self._validate(tx, wid, graph)
            return summary(graph)

    def _new(self, tx: Connection, name: str, graph: Graph, *, copied: bool = False) -> Workflow:
        if not name.strip():
            raise Rejected(Problem("invalid", "名称不能为空", field="name"))
        if copied:
            nodes = []
            for node in graph.nodes:
                if isinstance(node.config, TriggerNode):
                    new_id = identity()
                    node = replace(node, config=replace(node.config, trigger_id=new_id))
                nodes.append(node)
            graph = replace(graph, nodes=tuple(nodes))
        controls = tuple(
            TriggerControl(node.config.trigger_id, node.config.name, True, False)
            for node in graph.nodes
            if isinstance(node.config, TriggerNode)
        )
        w = Workflow(identity(), name, identity(), True, False, False, controls)
        self._validate(tx, w.workflow_id, graph)
        tx.execute("INSERT INTO wf_workflows VALUES (?,?,?)", (w.workflow_id, w.revision_id, dump(w)))
        tx.execute(
            "INSERT INTO wf_revisions VALUES (?,?,?)",
            (w.revision_id, w.workflow_id, dump(Revision(w.workflow_id, w.revision_id, graph))),
        )
        return w

    def create(self, name: str, key: str) -> Workflow:
        """
        新图从空修订开始，暂停且不授权。
        """
        return self._command("create", "", key, name, Workflow, lambda tx: self._new(tx, name, Graph((), ())))

    def copy(self, wid: str, name: str, key: str) -> Workflow:
        """
        复制当前修订，不继承许可、运行或历史。
        """
        return self._command(
            "copy",
            wid,
            key,
            name,
            Workflow,
            lambda tx: self._new(tx, name, revision(tx, wid, workflow(tx, wid).revision_id).graph, copied=True),
        )

    def save(self, wid: str, expected_revision_id: str, graph: Graph, key: str) -> Revision:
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

        def apply(tx: Connection) -> Revision:
            w = workflow(tx, wid)
            _expected(w, expected_revision_id)
            if w.archived:
                raise Rejected(Problem("paused", "归档图不可修改"))
            self._validate(tx, wid, graph)
            r = Revision(wid, identity(), graph)
            saved_names = {
                node.config.trigger_id: node.config.name for node in graph.nodes if isinstance(node.config, TriggerNode)
            }
            previous = {control.trigger_id: control for control in w.triggers}
            removed = set(previous) - set(saved_names)
            if removed:
                placeholders = ",".join("?" for _ in removed)
                for (data,) in tx.execute(
                    f"SELECT data FROM wf_runs WHERE workflow=? AND trigger_id IN ({placeholders}) AND active=1",
                    (wid, *removed),
                ).fetchall():
                    self._end(tx, load(Run, data), "interrupted")
            controls = tuple(
                replace(previous[trigger_id], name=saved_names[trigger_id])
                if trigger_id in previous
                else TriggerControl(trigger_id, saved_names[trigger_id], True, False)
                for trigger_id in saved_names
            )
            tx.execute("INSERT INTO wf_revisions VALUES (?,?,?)", (r.revision_id, wid, dump(r)))
            tx.execute(
                "UPDATE wf_workflows SET revision=?,data=? WHERE id=?",
                (r.revision_id, dump(replace(w, revision_id=r.revision_id, triggers=controls)), wid),
            )
            return r

        return self._command("save", wid, key, (expected_revision_id, graph), Revision, apply)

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
                w = replace(w, paused=False)
            elif action == "restore":
                if not w.archived:
                    raise Rejected(Problem("busy", "图未归档"))
                self._validate(tx, wid, revision(tx, wid, w.revision_id).graph)
                w = replace(w, archived=False, paused=True, authorized=False)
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

    def pause_trigger(self, wid: str, trigger_id: str, key: str) -> Workflow:
        """
        暂停一个入口并中断其活动轮次，其他入口及共享来源不受影响。
        """

        def apply(tx: Connection) -> Workflow:
            w = workflow(tx, wid)
            if w.archived:
                raise Rejected(Problem("paused", "归档图须先恢复", workflow_id=wid, trigger_id=trigger_id))
            controls = tuple(
                replace(control, paused=True) if control.trigger_id == trigger_id else control for control in w.triggers
            )
            if controls == w.triggers and not any(item.trigger_id == trigger_id for item in w.triggers):
                raise Rejected(Problem("not_found", "未找到触发入口", workflow_id=wid, trigger_id=trigger_id))
            for (data,) in tx.execute(
                "SELECT data FROM wf_runs WHERE workflow=? AND trigger_id=? AND active=1", (wid, trigger_id)
            ).fetchall():
                self._end(tx, load(Run, data), "interrupted")
            w = replace(w, triggers=controls)
            tx.execute("UPDATE wf_workflows SET data=? WHERE id=?", (dump(w), wid))
            return w

        return self._command("pause_trigger", wid, key, trigger_id, Workflow, apply)

    def resume_trigger(self, wid: str, trigger_id: str, key: str) -> Workflow:
        """
        恢复一个入口的新轮接纳；整图暂停时入口恢复也不会启动轮次。
        """

        def apply(tx: Connection) -> Workflow:
            w = workflow(tx, wid)
            if w.archived:
                raise Rejected(Problem("paused", "归档图须先恢复", workflow_id=wid, trigger_id=trigger_id))
            if not any(control.trigger_id == trigger_id for control in w.triggers):
                raise Rejected(Problem("not_found", "未找到触发入口", workflow_id=wid, trigger_id=trigger_id))
            w = replace(
                w,
                triggers=tuple(
                    replace(control, paused=False) if control.trigger_id == trigger_id else control
                    for control in w.triggers
                ),
            )
            tx.execute("UPDATE wf_workflows SET data=? WHERE id=?", (dump(w), wid))
            return w

        return self._command("resume_trigger", wid, key, trigger_id, Workflow, apply)

    def _interrupt(self, tx: Connection, wid: str) -> None:
        for (data,) in tx.execute("SELECT data FROM wf_runs WHERE workflow=? AND active=1", (wid,)).fetchall():
            r = load(Run, data)
            self._end(tx, r, "interrupted")

    def _end(
        self, tx: Connection, r: Run, status: Literal["interrupted", "timed_out", "failed", "succeeded", "partial"]
    ) -> None:
        for (data,) in tx.execute("SELECT data FROM wf_results WHERE run=?", (r.run_id,)).fetchall():
            result = load(NodeResult, data)
            if result.status in ("waiting", "running") and status in ("interrupted", "timed_out", "failed"):
                tx.execute(
                    "UPDATE wf_results SET data=? WHERE id=?", (dump(replace(result, status=status)), result.result_id)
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
