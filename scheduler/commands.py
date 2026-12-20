"""
工作流管理命令与历史读取；每个变更使用一个显式短事务，持久化访问全部经类型化 WorkflowStore 完成。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Literal

from contracts.common import Clock, EntryImpact, Page, Problem, Rejected, Subject
from contracts.data import MarketData
from contracts.execution import Execution
from contracts.formulas import Dependencies, Formulas
from contracts.ledger import Ledger, TradingEnvironment
from contracts.runtime import ReadTx, UnitOfWork, WriteTx
from contracts.sources import Sources
from contracts.workflows import (
    Entry,
    EntryEvent,
    EntryEventStatus,
    EntryOverview,
    Graph,
    GraphWarning,
    Member,
    MemberTrace,
    MemberTraceHop,
    NodeResult,
    OpenOrdersNode,
    PortResult,
    PositionsNode,
    Revision,
    Run,
    SavedRevision,
    ScheduleSkip,
    SecuritiesNode,
    SortNode,
    SourceNode,
    TriggerNode,
    WatchlistEventSchedule,
    WatchlistNode,
    WatchlistWriteNode,
    Workflow,
    WorkflowDraft,
    WorkflowDraftState,
    is_event_schedule,
)
from scheduler.diagnostics import diagnose_graph
from scheduler.fields import WatchlistFieldMeta, collect_available_fields
from scheduler.graph import Step, analyze, revision_impact, unit_ids, uses, watchlist_ids
from scheduler.schedules import next_slot
from scheduler.store import dump, identity
from scheduler.watchlists import WatchlistService
from storage.workflows import RunMemberEntry, WorkflowStore


def _expected(w: Workflow, rid: str) -> None:
    if w.revision_id != rid:
        raise Rejected(Problem("revision_conflict", "当前修订已改变，请重新载入", w.workflow_id, rid, w.revision_id))


def _named(name: str) -> str:
    if not name.strip():
        raise Rejected(Problem("invalid", "名称不能为空", field="name"))
    return name


class WorkflowCommands:
    """
    使用注入的业务服务、类型化工作流存储和时钟；构造不启动线程、不创建表、不触及真实连接。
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
        *,
        store: WorkflowStore | None = None,
        watchlists: WatchlistService | None = None,
    ) -> None:
        self.uow = uow
        self.sources = sources
        self.market = market
        self.formulas = formulas
        self.ledger = ledger
        self.execution = execution
        self.clock = clock
        self.store = store if store is not None else WorkflowStore()
        self.watchlists = watchlists

    def _require_workflow(self, tx: ReadTx, wid: str) -> Workflow:
        w = self.store.get_workflow(tx, wid)
        if w is None:
            raise Rejected(Problem("not_found", "未找到指定工作流资源"))
        return w

    def _require_workflow_summary(self, tx: ReadTx, wid: str) -> Workflow:
        w = self.store.get_workflow_summary(tx, wid)
        if w is None:
            raise Rejected(Problem("not_found", "未找到指定工作流资源"))
        return w

    def _require_revision(self, tx: ReadTx, wid: str, rid: str) -> Revision:
        rev = self.store.get_revision(tx, wid, rid)
        if rev is None:
            raise Rejected(Problem("not_found", "未找到指定工作流的修订", workflow_id=wid, revision_id=rid))
        return rev

    def _require_run(self, tx: ReadTx, rid: str) -> Run:
        run = self.store.get_run(tx, rid)
        if run is None:
            raise Rejected(Problem("not_found", "未找到指定工作流资源"))
        return run

    def _require_result(self, tx: ReadTx, result_id: str) -> NodeResult:
        state = self.store.get_result(tx, result_id)
        if state is None:
            raise Rejected(Problem("not_found", "未找到指定工作流资源"))
        return state

    def _validate_with_signals(self, tx: ReadTx, wid: str, g: Graph) -> tuple[tuple[Step, ...], dict[str, set[str]]]:
        steps = analyze(g)
        constant_uses: set[str] = set()
        constant_outputs: dict[str, frozenset[str]] = {}
        signal_outputs: dict[str, set[str]] = {}
        for step in steps:
            n = step.node
            ids = unit_ids(n.config)
            if ids and {u.unit_id for u in self.ledger.units(tx, ids) if not u.archived} != set(ids):
                raise Rejected(Problem("invalid", "交易单元不存在或已归档", wid, node_id=n.node_id, field="unit_ids"))
            if self.watchlists is not None:
                for wl_id in watchlist_ids(n.config):
                    if not self.watchlists.exists(tx, wl_id):
                        raise Rejected(
                            Problem("invalid", "目标股票池不存在", wid, node_id=n.node_id, field="watchlist_id")
                        )
            for u in uses(n.config):
                try:
                    deps = self.formulas.validate_use(tx, u, step.context)
                except Rejected as exc:
                    raise Rejected(replace(exc.problem, workflow_id=wid, node_id=n.node_id)) from exc
                if isinstance(deps, Dependencies):
                    if isinstance(n.config, SortNode) and deps.position_fields and len(step.holding_unit_ids) > 1:
                        raise Rejected(
                            Problem(
                                "invalid",
                                "多单元持仓排序不能直接引用未指定单元的持仓字段",
                                wid,
                                node_id=n.node_id,
                                field="terms",
                            )
                        )
                    key = dump(u)
                    if deps.constant_only:
                        constant_uses.add(key)
                    if deps.constant_outputs:
                        constant_outputs[key] = frozenset(deps.constant_outputs)
                    if deps.signal_outputs:
                        signal_outputs.setdefault(u.formula_id, set()).update(deps.signal_outputs)
        if constant_uses or constant_outputs or signal_outputs:
            try:
                steps = analyze(
                    g,
                    constant_uses=constant_uses,
                    constant_outputs=constant_outputs,
                    signal_outputs=signal_outputs,
                )
            except Rejected as exc:
                raise Rejected(replace(exc.problem, workflow_id=wid)) from exc
        return steps, signal_outputs

    def _validate(self, tx: ReadTx, wid: str, g: Graph) -> tuple[Step, ...]:
        steps, _ = self._validate_with_signals(tx, wid, g)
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

    def validate(self, wid: str, graph: Graph) -> tuple[GraphWarning, ...]:
        """
        仅验证草稿，不改变当前修订；校验通过后返回非阻断的规则诊断警告。

        :param wid: 工作流标识。
        :param graph: 待校验的完整工作流草稿。
        :return: 非阻断诊断警告元组（不阻止保存）。
        """
        self._validate_sources(wid, graph)
        with self.uow.read() as tx:
            self._require_workflow(tx, wid)
            _, signal_outputs = self._validate_with_signals(tx, wid, graph)
        return diagnose_graph(graph, signal_outputs=signal_outputs)

    def available_watchlist_fields(self, graph: Graph) -> dict[str, tuple[WatchlistFieldMeta, ...]]:
        """
        收集草稿图中引用的股票池已知入池快照字段元数据（合并当前有效成员快照与工作流写入节点的上游计算字段）。
        """
        wl_ids: set[str] = set()
        for node in graph.nodes:
            if isinstance(node.config, WatchlistNode) and node.config.watchlist_id.strip():
                wl_ids.add(node.config.watchlist_id)
            elif (
                isinstance(node.config, TriggerNode)
                and isinstance(node.config.schedule, WatchlistEventSchedule)
                and node.config.schedule.watchlist_id.strip()
            ):
                wl_ids.add(node.config.schedule.watchlist_id)
        if not wl_ids:
            return {}
        by_wl: dict[str, dict[str, WatchlistFieldMeta]] = {wid: {} for wid in wl_ids}
        if self.watchlists is not None:
            for wid in wl_ids:
                try:
                    _, members = self.watchlists.read_members(wid)
                except Rejected:
                    continue
                for member in members:
                    for sf in member.snapshot_fields:
                        by_wl[wid].setdefault(
                            sf.name,
                            WatchlistFieldMeta(sf.name, sf.unit, f"入池快照命名字段「{sf.name}」"),
                        )

        graphs_to_scan: list[Graph] = [graph]
        with self.uow.read() as tx:
            for wf, rev in self.store.list_current_revisions(tx):
                if not wf.archived:
                    graphs_to_scan.append(rev.graph)
        for scan_graph in graphs_to_scan:
            for node in scan_graph.nodes:
                cfg = node.config
                if not isinstance(cfg, WatchlistWriteNode) or cfg.watchlist_id not in by_wl:
                    continue
                if cfg.capture_fields:
                    for name in cfg.capture_fields:
                        cleaned = name.strip()
                        if cleaned:
                            by_wl[cfg.watchlist_id].setdefault(
                                cleaned,
                                WatchlistFieldMeta(cleaned, "number", f"入池快照命名字段「{cleaned}」"),
                            )
                else:
                    upstream = collect_available_fields(scan_graph, node.node_id)
                    for item in upstream:
                        if item.namespace == "computed":
                            by_wl[cfg.watchlist_id].setdefault(
                                item.field,
                                WatchlistFieldMeta(item.field, item.unit, f"入池快照命名字段「{item.field}」"),
                            )
        return {wid: tuple(meta_map.values()) for wid, meta_map in by_wl.items()}

    def _new(self, tx: WriteTx, name: str, graph: Graph) -> Workflow:
        w = Workflow(identity(), _named(name), identity(), True, False, False, False)
        self._validate(tx, w.workflow_id, graph)
        self.store.insert_workflow(tx, w)
        self.store.insert_revision(tx, Revision(w.workflow_id, w.revision_id, graph))
        self._sync_entries(tx, w.workflow_id, graph)
        return self._require_workflow_summary(tx, w.workflow_id)

    def _sync_entries(self, tx: WriteTx, wid: str, graph: Graph) -> None:
        current = self.store.list_entry_ids(tx, wid)
        now = self.clock.now()
        for node in graph.nodes:
            if isinstance(node.config, TriggerNode):
                prev = self.store.get_entry(tx, wid, node.node_id)
                self.store.upsert_entry(tx, wid, node.node_id, node.config)
                if (
                    prev is not None
                    and is_event_schedule(prev.config.schedule)
                    and prev.config.schedule.mode != node.config.schedule.mode
                ):
                    self.store.expire_queued_events(
                        tx,
                        now=now,
                        reason="入口调度模式已变更，原排队事件已失效不补发",
                        workflow_id=wid,
                        entry_id=node.node_id,
                    )
                current.discard(node.node_id)
        for entry_id in current:
            self._revoke_entry(tx, wid, entry_id, "入口已删除")
            self._interrupt(tx, wid, entry_id)
            self.store.expire_queued_events(
                tx,
                now=now,
                reason="入口已删除，排队事件已失效不补发",
                workflow_id=wid,
                entry_id=entry_id,
            )
            self.store.delete_entry(tx, wid, entry_id)

    def list_entries(self, wid: str, offset: int = 0, limit: int = 50) -> Page[EntryOverview]:
        """
        分页查询当前入口状态和下一次自动调度，按创建顺序返回。
        """
        now = self.clock.now()
        with self.uow.read() as tx:
            w = self._require_workflow(tx, wid)
            records, total = self.store.list_entries_page(tx, wid, offset=offset, limit=limit)
            entries: list[EntryOverview] = []
            for record in records:
                schedule = record.config.schedule
                due, reason = (None, None) if w.archived or record.paused else next_slot(schedule, now, self.market)
                active_run_id = self.store.find_active_run_id(tx, wid, record.entry_id)
                skip_items, skip_total = self.store.list_skips_page(tx, wid, record.entry_id, offset=0, limit=1)
                queued_cnt, blocked_cnt, latest_evt = self.store.summarize_entry_events(tx, wid, record.entry_id)
                entries.append(
                    EntryOverview(
                        record.entry_id,
                        record.name,
                        record.paused,
                        record.live_authorized,
                        record.simulated_authorized,
                        schedule,
                        due,
                        reason,
                        active_run_id,
                        next(iter(skip_items), None),
                        skip_total,
                        queued_event_count=queued_cnt,
                        loop_blocked_event_count=blocked_cnt,
                        latest_event=latest_evt,
                    )
                )
            return Page(tuple(entries), total, now)

    def list_skips(self, wid: str, eid: str, offset: int, limit: int) -> Page[ScheduleSkip]:
        """
        分页查询该稳定入口的实际跳过记录，最新的在前。
        """
        with self.uow.read() as tx:
            self._require_workflow(tx, wid)
            items, total = self.store.list_skips_page(tx, wid, eid, offset=offset, limit=limit)
            return Page(items, total, self.clock.now())

    def list_entry_events(
        self,
        wid: str,
        eid: str,
        *,
        status: EntryEventStatus | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> Page[EntryEvent]:
        """
        分页查询指定事件入口的排队、派发、去重、过期与防循环事件记录（最新在前）。
        """
        with self.uow.read() as tx:
            self._require_workflow(tx, wid)
            if self.store.get_entry(tx, wid, eid) is None:
                raise Rejected(Problem("not_found", "未找到入口", wid, entry_id=eid))
            items, total = self.store.list_entry_events_page(tx, wid, eid, status=status, offset=offset, limit=limit)
            return Page(items, total, self.clock.now())

    def control_entry(self, wid: str, entry_id: str, action: Literal["pause", "resume"]) -> Entry:
        """
        暂停只中断该入口的活动轮次；重复请求只是再次写入相同状态。
        """
        with self.uow.write() as tx:
            if self._require_workflow(tx, wid).archived:
                raise Rejected(Problem("paused", "归档图须先恢复", wid, entry_id=entry_id))
            record = self.store.get_entry(tx, wid, entry_id)
            if record is None:
                raise Rejected(Problem("not_found", "未找到入口", wid, entry_id=entry_id))
            paused = action == "pause"
            self.store.set_entry_paused(tx, wid, entry_id, paused)
            if paused:
                self._revoke_entry(tx, wid, entry_id, "入口已暂停")
                self._interrupt(tx, wid, entry_id)
                self.store.interrupt_condition_streaks(tx, workflow_id=wid)
                self.store.expire_queued_events(
                    tx,
                    now=self.clock.now(),
                    reason="入口已暂停，排队事件已失效不补发",
                    workflow_id=wid,
                    entry_id=entry_id,
                )
            return Entry(entry_id, record.name, paused, record.live_authorized, record.simulated_authorized)

    def authorize_entry(self, wid: str, entry_id: str, environment: TradingEnvironment, authorized: bool) -> Entry:
        """
        按交易环境修改入口提交授权，保持计算控制状态及另一环境授权不变。
        """
        with self.uow.write() as tx:
            if self._require_workflow(tx, wid).archived:
                raise Rejected(Problem("paused", "归档图须先恢复", wid, entry_id=entry_id))
            record = self.store.get_entry(tx, wid, entry_id)
            if record is None:
                raise Rejected(Problem("not_found", "未找到入口", wid, entry_id=entry_id))
            self.store.set_entry_authorized(tx, wid, entry_id, environment, authorized)
            if not authorized:
                env_name = "实盘" if environment == "live" else "模拟"
                self._revoke_entry(tx, wid, entry_id, f"入口禁止{env_name}提交", environment=environment)
            return Entry(
                entry_id,
                record.name,
                record.paused,
                authorized if environment == "live" else record.live_authorized,
                authorized if environment == "simulated" else record.simulated_authorized,
            )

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
            graph = self._require_revision(tx, wid, self._require_workflow(tx, wid).revision_id).graph
            entries = {n.node_id: identity() for n in graph.nodes if isinstance(n.config, TriggerNode)}
            copied = Graph(
                tuple(replace(n, node_id=entries[n.node_id]) if n.node_id in entries else n for n in graph.nodes),
                tuple(
                    replace(e, source_node_id=entries[e.source_node_id]) if e.kind == "start" else e
                    for e in graph.edges
                ),
            )
            return self._new(tx, name, copied)

    def _preflight_expected_revision(self, wid: str, expected_revision_id: str) -> None:
        with self.uow.read() as tx:
            _expected(self._require_workflow(tx, wid), expected_revision_id)

    def _revalidate_expected_revision(self, tx: ReadTx, wid: str, expected_revision_id: str) -> Workflow:
        w = self._require_workflow(tx, wid)
        _expected(w, expected_revision_id)
        return w

    def get_draft(self, wid: str) -> WorkflowDraftState:
        """
        读取工作流未保存草稿状态；不存在工作流时拒绝。

        :param wid: 工作流标识。
        :return: 草稿状态（含最新单调序号与可选草稿）。
        :raises Rejected: 工作流不存在时抛出 `not_found`。
        """
        with self.uow.read() as tx:
            self._require_workflow(tx, wid)
            return self.store.get_draft_state(tx, wid)

    def save_draft(self, wid: str, base_revision_id: str, draft_version: int, graph: Graph) -> WorkflowDraft:
        """
        暂存未完成画布草稿；不校验整图完整性、不产生正式修订、不改变正在运行或下次正式运行的配置。

        :param wid: 工作流标识。
        :param base_revision_id: 草稿依据的底稿修订标识。
        :param draft_version: 客户端单调递增的暂存序号。
        :param graph: 待暂存的草稿图。
        :return: 持久化后的草稿对象。
        :raises Rejected: 工作流不存在、已归档或暂存序号落后时抛出。
        """
        if draft_version < 1:
            raise Rejected(Problem("invalid", "草稿暂存序号须为正整数", workflow_id=wid, field="draft_version"))
        with self.uow.write() as tx:
            self._active(tx, wid)
            return self.store.save_draft(tx, wid, base_revision_id, draft_version, self.clock.now(), graph)

    def discard_draft(self, wid: str, draft_version: int | None = None) -> WorkflowDraftState:
        """
        放弃工作流当前未保存草稿并推进防复活序号。

        :param wid: 工作流标识。
        :param draft_version: 可选的客户端放弃序号。
        :return: 放弃后的空草稿状态及新序号。
        :raises Rejected: 工作流不存在或指定序号落后于更新的活动草稿时抛出。
        """
        if draft_version is not None and draft_version < 1:
            raise Rejected(Problem("invalid", "草稿放弃序号须为正整数", workflow_id=wid, field="draft_version"))
        with self.uow.write() as tx:
            w = self._require_workflow(tx, wid)
            return self.store.discard_draft(tx, wid, w.revision_id, self.clock.now(), draft_version)

    def save(
        self,
        wid: str,
        expected_revision_id: str,
        graph: Graph,
        *,
        draft_version: int | None = None,
    ) -> SavedRevision:
        """
        事务内检查预期修订、引用及完整图；保存不影响已开始的轮次。
        失败时保留草稿；成功时若提供 `draft_version`，仅清理不晚于该序号的草稿。
        """
        if draft_version is not None and draft_version < 1:
            raise Rejected(Problem("invalid", "草稿序号须为正整数", workflow_id=wid, field="draft_version"))
        self._preflight_expected_revision(wid, expected_revision_id)
        self._validate_sources(wid, graph)
        with self.uow.write() as tx:
            w = self._revalidate_expected_revision(tx, wid, expected_revision_id)
            if w.archived:
                raise Rejected(Problem("paused", "归档图不可修改"))
            steps = self._validate(tx, wid, graph)
            impact = revision_impact(w, self._require_revision(tx, wid, expected_revision_id).graph, graph, steps)
            self._sync_entries(tx, wid, graph)
            r = Revision(wid, identity(), graph)
            self.store.insert_revision(tx, r)
            self.store.update_workflow(tx, replace(w, revision_id=r.revision_id))
            if draft_version is not None:
                self.store.clear_draft_up_to(tx, wid, r.revision_id, draft_version, self.clock.now())
            return SavedRevision(wid, r.revision_id, graph, impact)

    def preview_impact(self, wid: str, expected_revision_id: str, graph: Graph) -> tuple[EntryImpact, ...]:
        """
        与编辑器底稿比较入口覆盖，不发起外部读取或写入修订。
        """
        with self.uow.read() as tx:
            w = self._require_workflow(tx, wid)
            _expected(w, expected_revision_id)
            return revision_impact(
                w, self._require_revision(tx, wid, expected_revision_id).graph, graph, analyze(graph)
            )

    def _active(self, tx: ReadTx, wid: str) -> Workflow:
        w = self._require_workflow(tx, wid)
        if w.archived:
            raise Rejected(Problem("paused", "归档图须先恢复"))
        return w

    def rename(self, wid: str, name: str) -> Workflow:
        """
        改名不影响轮次、暂停或提交许可。
        """
        with self.uow.write() as tx:
            w = replace(self._active(tx, wid), name=_named(name))
            self.store.update_workflow(tx, w)
            return self._require_workflow_summary(tx, wid)

    def authorize(self, wid: str, environment: TradingEnvironment, authorized: bool) -> Workflow:
        """
        按交易环境批量设置当前所有入口的提交授权；禁止时同事务仅失效该环境未发送计划，允许时不恢复旧轮。
        """
        with self.uow.write() as tx:
            self._active(tx, wid)
            self.store.set_workflow_entries_authorized(tx, wid, authorized, environment=environment)
            if not authorized:
                env_name = "实盘" if environment == "live" else "模拟"
                self.execution.invalidate_unsent(tx, wid, f"整图禁止{env_name}提交", environment=environment)
                self.store.revoke_workflow_runs(tx, wid, environment=environment)
            return self._require_workflow_summary(tx, wid)

    def control(self, wid: str, action: Literal["pause", "resume", "archive", "restore"]) -> Workflow:
        """
        批量控制入口启停或归档/恢复工作流；暂停与归档的中断、轮次撤回与未发计划失效在同一事务内。
        """
        with self.uow.write() as tx:
            w = self._require_workflow(tx, wid)
            if action == "restore":
                if not w.archived:
                    raise Rejected(Problem("busy", "图未归档"))
                self._validate(tx, wid, self._require_revision(tx, wid, w.revision_id).graph)
                w = replace(w, archived=False, paused=True, live_authorized=False, simulated_authorized=False)
                self.store.reset_workflow_entries_on_restore(tx, wid)
                self.store.update_workflow(tx, w)
            elif action == "resume":
                self._active(tx, wid)
                self.store.set_workflow_entries_paused(tx, wid, False)
            elif action == "pause":
                self._active(tx, wid)
                self.store.set_workflow_entries_paused(tx, wid, True)
                self.execution.invalidate_unsent(tx, wid, "暂停")
                self.store.revoke_workflow_runs(tx, wid)
                self._interrupt(tx, wid)
                self.store.interrupt_condition_streaks(tx, workflow_id=wid)
                self.store.expire_queued_events(
                    tx,
                    now=self.clock.now(),
                    reason="工作流已暂停，排队事件已失效不补发",
                    workflow_id=wid,
                )
            else:
                w = replace(w, paused=True, archived=True, live_authorized=False, simulated_authorized=False)
                self.store.set_workflow_entries_paused(tx, wid, True)
                self.store.set_workflow_entries_authorized(tx, wid, False)
                self.execution.invalidate_unsent(tx, wid, "归档")
                self.store.revoke_workflow_runs(tx, wid)
                self._interrupt(tx, wid)
                self.store.expire_queued_events(
                    tx,
                    now=self.clock.now(),
                    reason="工作流已归档，排队事件已失效不补发",
                    workflow_id=wid,
                )
                self.store.interrupt_condition_streaks(tx, workflow_id=wid)
                self.store.update_workflow(tx, w)
            return self._require_workflow_summary(tx, wid)

    def _invalidate_revoked_run_plans(
        self,
        tx: WriteTx,
        wid: str,
        reason: str,
        revoked_run_ids: frozenset[str],
        environment: TradingEnvironment | None,
    ) -> None:
        self.execution.invalidate_unsent(tx, wid, reason, run_ids=revoked_run_ids, environment=environment)

    def _revoke_entry(
        self,
        tx: WriteTx,
        wid: str,
        entry_id: str,
        reason: str,
        *,
        environment: TradingEnvironment | None = None,
    ) -> None:
        revoked_run_ids = self.store.revoke_entry_runs(tx, wid, entry_id, environment=environment)
        if revoked_run_ids:
            self._invalidate_revoked_run_plans(tx, wid, reason, revoked_run_ids, environment)

    def _interrupt(self, tx: WriteTx, wid: str, entry_id: str | None = None) -> None:
        for run in self.store.list_active_runs(tx, workflow_id=wid, entry_id=entry_id):
            self._end(tx, run, "interrupted")

    def _end(
        self,
        tx: WriteTx,
        r: Run,
        status: Literal["interrupted", "timed_out", "failed", "succeeded", "partial"],
        failure: Problem | None = None,
    ) -> None:
        for result in self.store.list_run_results(tx, r.run_id):
            if result.status in ("waiting", "running") and status in ("interrupted", "timed_out", "failed"):
                problem = result.problem
                if status == "timed_out":
                    problem = Problem("timeout", "已到本轮最长运行期限", r.workflow_id, node_id=result.node_id)
                elif failure is not None:
                    problem = (
                        failure
                        if result.node_id == failure.node_id
                        else Problem("blocked", "轮次因其他节点异常终止", r.workflow_id, node_id=result.node_id)
                    )
                updated_ports = tuple(replace(port, status=status, total=0, skipped_total=0) for port in result.ports)
                deadline_reason = "本轮最长运行期限" if status == "timed_out" else result.deadline_reason
                self.store.update_result(
                    tx,
                    replace(
                        result, status=status, problem=problem, ports=updated_ports, deadline_reason=deadline_reason
                    ),
                )
        self.store.finish_run(tx, replace(r, status=status, ended_at=self.clock.now()))

    def get_workflow_in_tx(self, tx: ReadTx, wid: str) -> Workflow:
        """
        在已有只读事务内读取工作流汇总控制状态，供跨模块页面聚合复用同一快照。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param wid: 工作流标识。
        :return: 汇总后的工作流控制状态。
        :raises Rejected: 指定工作流不存在时抛出 `not_found`。
        """
        return self._require_workflow_summary(tx, wid)

    def get_run_in_tx(self, tx: ReadTx, rid: str) -> Run:
        """
        在已有只读事务内读取指定轮次状态，供跨模块页面聚合复用同一快照。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param rid: 轮次标识。
        :return: 轮次对象。
        :raises Rejected: 指定轮次不存在时抛出 `not_found`。
        """
        return self._require_run(tx, rid)

    def get_workflow(self, wid: str) -> Workflow:
        """
        返回当前工作流及控制状态。
        """
        with self.uow.read() as tx:
            return self.get_workflow_in_tx(tx, wid)

    def get_revision(self, wid: str, rid: str) -> Revision:
        """
        读取指定整图修订。
        """
        with self.uow.read() as tx:
            return self._require_revision(tx, wid, rid)

    def get_run(self, rid: str) -> Run:
        """
        返回轮次状态和原始期限。
        """
        with self.uow.read() as tx:
            return self.get_run_in_tx(tx, rid)

    def workflows_in_tx(self, tx: ReadTx, *, offset: int = 0, limit: int = 50) -> tuple[Workflow, ...]:
        """
        在已有只读事务内按创建顺序读取工作流汇总列表。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param offset: 偏移条数。
        :param limit: 返回条数上限。
        :return: 汇总后的工作流元组。
        """
        return self.store.list_workflow_summaries_slice(tx, offset=offset, limit=limit)

    def runs_in_tx(
        self, tx: ReadTx, *, status: str | None = None, offset: int = 0, limit: int | None = 50
    ) -> tuple[Run, ...]:
        """
        在已有只读事务内按接纳倒序读取全部工作流的轮次列表；limit 为空时返回全部匹配轮次。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param status: 可选轮次状态过滤；为空时返回全部状态。
        :param offset: 偏移条数。
        :param limit: 返回条数上限；为空时不限制。
        :return: 轮次元组。
        """
        return self.store.list_runs_slice(tx, status=status, offset=offset, limit=limit)

    def workflow_activity_counts_in_tx(self, tx: ReadTx) -> tuple[int, int]:
        """
        在已有只读事务内统计全部工作流中的未归档数与运行中（至少有一个运行中入口）数量。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :return: `(未归档工作流数, 运行中工作流数)`。
        """
        all_workflows = self.store.list_all_workflow_summaries(tx)
        active = [w for w in all_workflows if not w.archived]
        running = sum(1 for w in active if w.run_state != "paused")
        return len(active), running

    def run_environments_in_tx(
        self,
        tx: ReadTx,
        runs: Sequence[Run],
        unit_env: Mapping[str, TradingEnvironment],
    ) -> dict[str, frozenset[TradingEnvironment]]:
        """
        根据各轮次所依据修订的入口覆盖节点与交易单元归属，判定每个轮次涉及的交易环境集合。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param runs: 待判定交易环境的轮次序列。
        :param unit_env: 交易单元身份到交易环境的映射。
        :return: run_id 到涉及交易环境集合（空、单环境或双环境）的映射。
        """
        revisions: dict[tuple[str, str], Revision | None] = {}
        result: dict[str, frozenset[TradingEnvironment]] = {}
        for run in runs:
            key = (run.workflow_id, run.revision_id)
            if key not in revisions:
                revisions[key] = self.store.get_revision(tx, run.workflow_id, run.revision_id)
            rev = revisions[key]
            if rev is None:
                result[run.run_id] = frozenset()
                continue
            node_set = set(run.node_ids)
            envs: set[TradingEnvironment] = set()
            for node in rev.graph.nodes:
                if node.node_id not in node_set:
                    continue
                for uid in unit_ids(node.config):
                    env = unit_env.get(uid)
                    if env is not None:
                        envs.add(env)
            result[run.run_id] = frozenset(envs)
        return result

    def list_workflows(self, offset: int = 0, limit: int = 50) -> Page[Workflow]:
        """
        分页列出工作流，包含可恢复的归档图。
        """
        with self.uow.read() as tx:
            items, total = self.store.list_workflow_summaries(tx, offset=offset, limit=limit)
            return Page(items, total, self.clock.now())

    def list_runs(self, wid: str, offset: int = 0, limit: int = 50) -> Page[Run]:
        """
        列出指定图的历史，最近接纳的轮次在前。
        """
        with self.uow.read() as tx:
            self._require_workflow(tx, wid)
            items, total = self.store.list_runs_page(tx, workflow_id=wid, offset=offset, limit=limit)
            return Page(items, total, self.clock.now())

    def list_all_runs(self, status: str | None = None, offset: int = 0, limit: int = 50) -> Page[Run]:
        """
        跨全部工作流列出轮次，最近接纳的在前；供首屏汇总失败、超时等待处理轮次。

        :param status: 仅返回该状态的轮次；为空返回全部状态。
        :return: 过滤后分页，total 为过滤后总数。
        """
        with self.uow.read() as tx:
            items, total = self.store.list_runs_page(tx, status=status, offset=offset, limit=limit)
            return Page(items, total, self.clock.now())

    def results(self, rid: str, offset: int = 0, limit: int = 50) -> Page[NodeResult]:
        """
        返回轮次节点结果（含全部输出端口结果），包括等待与失败节点。
        """
        with self.uow.read() as tx:
            self._require_run(tx, rid)
            items, total = self.store.list_results_page(tx, rid, offset=offset, limit=limit)
            return Page(items, total, self.clock.now())

    def port_result(self, run_id: str, node_id: str, port_id: str) -> PortResult:
        """
        按 `(run_id, node_id, port_id)` 唯一定位单个输出端口的持久化结果。

        :param run_id: 轮次标识。
        :param node_id: 节点标识。
        :param port_id: 输出端口稳定身份。
        :return: 出口结果对象。
        :raises Rejected: 轮次或指定出口结果不存在时抛出 `not_found`。
        """
        with self.uow.read() as tx:
            self._require_run(tx, run_id)
            port_res = self.store.get_port_result(tx, run_id, node_id, port_id)
            if port_res is None:
                raise Rejected(Problem("not_found", "未找到指定出口结果", node_id=node_id, port_id=port_id))
            return port_res

    def port_members(
        self,
        run_id: str,
        node_id: str,
        port_id: str,
        offset: int = 0,
        limit: int = 50,
        *,
        skipped: bool = False,
    ) -> Page[Member]:
        """
        按 `(run_id, node_id, port_id)` 读取指定输出端口的持久化成员分页，不重新抓取或计算。

        :param run_id: 轮次标识。
        :param node_id: 节点标识。
        :param port_id: 输出端口稳定身份。
        :param offset: 页内偏移条数。
        :param limit: 返回条数上限。
        :param skipped: 为 True 时读取该出口随带保留的不可计算成员。
        :return: 成员分页。
        :raises Rejected: 轮次或指定出口结果不存在时抛出 `not_found`。
        """
        with self.uow.read() as tx:
            self._require_run(tx, run_id)
            port_res = self.store.get_port_result(tx, run_id, node_id, port_id)
            if port_res is None:
                raise Rejected(Problem("not_found", "未找到指定出口结果", node_id=node_id, port_id=port_id))
            items, total = self.store.list_members_page(
                tx,
                port_res.result_id,
                port_id=port_id,
                kind="skipped" if skipped else "delivered",
                offset=offset,
                limit=limit,
            )
            return Page(items, total, self.clock.now())

    def members(
        self,
        result_id: str,
        offset: int = 0,
        limit: int = 50,
        *,
        port_id: str | None = None,
        skipped: bool = False,
    ) -> Page[Member]:
        """
        分别读取指定节点结果（及可选出口）的有效或不可计算成员持久化分页，不重新抓取或计算。

        :param result_id: 节点结果标识。
        :param offset: 页内偏移条数。
        :param limit: 返回条数上限。
        :param port_id: 可选输出端口标识；多出口节点查询成员时必须提供。
        :param skipped: 为 True 时读取不可计算成员。
        :return: 成员分页。
        :raises Rejected: 结果或端口不存在时抛出 `not_found`；多出口节点未指定 `port_id` 时抛出 `invalid`。
        """
        with self.uow.read() as tx:
            state = self._require_result(tx, result_id)
            kind: Literal["delivered", "skipped"] = "skipped" if skipped else "delivered"
            declared_ids = {port.port_id for port in state.ports}
            if port_id is not None:
                if port_id not in declared_ids:
                    raise Rejected(Problem("not_found", "未找到指定出口结果", node_id=state.node_id, port_id=port_id))
                target_port = port_id
            elif not state.ports:
                target_port = ""
            elif len(state.ports) == 1:
                target_port = state.ports[0].port_id
            else:
                raise Rejected(
                    Problem("invalid", "多出口节点查询成员须指定 port_id", node_id=state.node_id, field="port_id")
                )
            items, total = self.store.list_members_page(
                tx, result_id, port_id=target_port, kind=kind, offset=offset, limit=limit
            )
            return Page(items, total, self.clock.now())

    def member_trace(self, run_id: str, subject: Subject) -> MemberTrace:
        """
        基于指定轮次的原修订与持久化出口成员记录，反向重构单个成员的实际流转路径、经过连线与逐节点判断树，
        不触发任何行情、来源或公式重算。

        :param run_id: 轮次标识。
        :param subject: 待追溯的证券或持仓主体。
        :return: 成员实际路径与逐节点判断轨迹。
        :raises Rejected: 轮次或对应原修订不存在时抛出 `not_found`。
        """
        with self.uow.read() as tx:
            run = self._require_run(tx, run_id)
            rev = self._require_revision(tx, run.workflow_id, run.revision_id)
            results_by_node = {r.node_id: r for r in self.store.list_run_results(tx, run_id)}
            entries = self.store.list_run_member_entries(tx, run_id, subject)

        nodes_by_id = {n.node_id: n for n in rev.graph.nodes}
        incoming_data: dict[str, list[tuple[str, str]]] = {}
        for edge in rev.graph.edges:
            if edge.kind == "data":
                incoming_data.setdefault(edge.target_node_id, []).append((edge.source_node_id, edge.source_port_id))

        entries_by_node: dict[str, list[RunMemberEntry]] = {}
        for entry in entries:
            entries_by_node.setdefault(entry.node_id, []).append(entry)

        delivered_ports: set[tuple[str, str]] = set()
        visited_nodes: list[str] = []
        visited_set: set[str] = set()
        hops: list[MemberTraceHop] = []
        persisted_subject: Subject | None = None

        for node_id in run.node_ids:
            node = nodes_by_id.get(node_id)
            res = results_by_node.get(node_id)
            node_entries = entries_by_node.get(node_id)
            if node is None or res is None or not node_entries:
                continue
            delivered_rows = [item for item in node_entries if item.kind == "delivered"]
            skipped_rows = [item for item in node_entries if item.kind == "skipped"]

            if delivered_rows:
                chosen_rows = delivered_rows
            elif skipped_rows and (
                isinstance(node.config, (SourceNode, PositionsNode, OpenOrdersNode, SecuritiesNode))
                or any(src in delivered_ports for src in incoming_data.get(node_id, ()))
            ):
                chosen_rows = [skipped_rows[0]]
            else:
                continue

            visited_nodes.append(node_id)
            visited_set.add(node_id)
            for item in chosen_rows:
                member = item.member
                if persisted_subject is None and member.security.name:
                    persisted_subject = member.subject
                if item.kind == "delivered" and item.port_id:
                    delivered_ports.add((node_id, item.port_id))
                hops.append(
                    MemberTraceHop(
                        node_id=node_id,
                        node_kind=node.config.kind,
                        result_id=item.result_id,
                        result_status=res.status,
                        port_id=item.port_id or None,
                        member_kind=item.kind,
                        matched_port_id=member.matched_port_id,
                        stop_reason=member.stop_reason,
                        evaluations=member.evaluations,
                        outputs=member.outputs,
                        snapshot_ids=res.snapshot_ids,
                        rank=member.rank,
                        score=member.score,
                        shares=member.shares,
                        strategy_hit_count=member.strategy_hit_count,
                        source_ids=member.source_ids,
                        holdings=member.holdings,
                        trade_restricted=member.trade_restricted,
                        problem=member.problem,
                    )
                )

        edge_ids = tuple(
            edge.edge_id
            for edge in rev.graph.edges
            if edge.kind == "data"
            and (edge.source_node_id, edge.source_port_id) in delivered_ports
            and edge.target_node_id in visited_set
        )
        return MemberTrace(
            run_id=run_id,
            revision_id=run.revision_id,
            subject=persisted_subject or subject,
            node_ids=tuple(visited_nodes),
            edge_ids=edge_ids,
            hops=tuple(hops),
        )
