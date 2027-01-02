"""
正式历史回测后台异步任务调度、画布回放零重算转存、双层净值基准绩效组装、分级追溯复盘与多报告并排对比服务。
"""

from __future__ import annotations

import copy
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from threading import Event, Lock
from typing import Literal
from uuid import uuid4

from tradedag_sdk.types import BEIJING, Clock, Problem, Rejected, Security, Side, Subject

from tradedag.advice import AdviceRouter, AdviceService
from tradedag.backtest._diagnostics import issue_node_count, skip_reason, top_skip_reasons
from tradedag.backtest._sql import (
    BacktestReportSortKey,
    BacktestStore,
    StoredBenchmark,
    StoredReportCore,
    StoredRoundBundle,
    StoredRoundPayload,
    detail_state_for_round,
)
from tradedag.backtest.analysis import attribution
from tradedag.backtest.clock import CLOSE_AUCTION_TIME
from tradedag.backtest.metrics import (
    ScopeLedger,
    build_comparison_response,
    compute_scope_performance,
    load_benchmark_nav_series,
    parse_benchmark_security,
)
from tradedag.backtest.models import (
    BacktestAttribution,
    BacktestComparisonResponse,
    BacktestComparisonTarget,
    BacktestConfigPreview,
    BacktestDailyPosition,
    BacktestDailySnapshot,
    BacktestDecision,
    BacktestDecisionCategory,
    BacktestDeleteResult,
    BacktestDividendRecord,
    BacktestEntryActivity,
    BacktestFillRecord,
    BacktestHoldingSummary,
    BacktestManualEntryPreview,
    BacktestMatchingConfig,
    BacktestOrderRecord,
    BacktestReportDetail,
    BacktestReportSummary,
    BacktestRoundSummary,
    BacktestRunDetail,
    BacktestScopePerformance,
    BacktestTaskStatus,
    BacktestUnitConfig,
    BacktestUnitOverride,
    BacktestWorkflowPreview,
    BacktestWorkflowSelection,
    CoalescedTriggerNotice,
    LockedBacktestConfig,
    LockedBacktestWorkflowMeta,
    LockedBacktestWorkflowSnapshot,
    ReplayCancelRecord,
    ReplayRoundSummary,
    UnsettledHoldingWarning,
)
from tradedag.backtest.replay import CanvasReplayManager
from tradedag.backtest.runner import (
    CENT,
    DEFAULT_LIVE_UNIT_INITIAL_CAPITAL,
    DEFAULT_VIRTUAL_UNIT_INITIAL_CAPITAL,
    BacktestRunArtifact,
    BacktestRunner,
    BacktestStoppedError,
    LockedWorkflowSpec,
    PreparedBacktestConfig,
    RecordedRoundTrace,
    SourcesBackendAdapter,
    member_trace_from_round,
    node_display_name,
    prepare_backtest_config,
    trace_run_stock_from_round,
)
from tradedag.formula.models import Formulas, FormulaSnapshot
from tradedag.kernel.calendar import XshgCalendar, closed_session_cutoff
from tradedag.kernel.errors import UntrustedBoundary, UntrustedFailure
from tradedag.kernel.types import ChangeTopic, HistoricalApproximations, Page, SortOrder
from tradedag.market.historical_cache import HistoricalMarketCache
from tradedag.market.point_in_time import PointInTimeSourceBackend
from tradedag.platform.logging import logger
from tradedag.sources.models import Sources
from tradedag.trading.ledger.service import WorkbenchLedger
from tradedag.trading.models import DEFAULT_SIMULATION_FEE, BookedFill, FeeRule, OrderTermination
from tradedag.trading.planning.planner import POSITION_LIMIT_SKIP_REASONS
from tradedag.trading.venues.sim_historical import HistoricalTickMatcher
from tradedag.watchlist.service import WatchlistService
from tradedag.workflow.environments.live import pin_providers
from tradedag.workflow.graph import analyze, unit_ids, uses, watchlist_ids
from tradedag.workflow.models import (
    CancelNode,
    IntervalSchedule,
    ManualSchedule,
    Member,
    MemberTrace,
    PortResult,
    PositionLimitNode,
    RunStockTrace,
    SourceNode,
    TraceNodeSummary,
    TradeNode,
    TriggerNode,
)
from tradedag.workflow.nodes import PortDelivery
from tradedag.workflow.service import WorkflowService

_SUMMARY_ONLY_NOTICE = "仅保留摘要与交易轮次依据"


@dataclass
class _RunningTaskHandle:
    report_id: str
    cancel_event: Event
    future: Future[None] | None = None


def _report_decisions(
    rounds: Sequence[StoredRoundBundle],
    daily: Mapping[str, Sequence[BacktestDailySnapshot]],
) -> Iterator[BacktestDecision]:
    today_limits: dict[tuple[str, date], BacktestDecision] = {}
    for bundle in rounds:
        source, payload = bundle.summary, bundle.payload
        for result in payload.node_results:
            for action in result.position_limit_actions:
                if action.outcome != "applied":
                    continue
                decision = BacktestDecision(
                    trading_date=source.trading_date,
                    kind=action.duration,
                    unit_id=action.unit_id,
                    source=source,
                    node_id=result.node_id,
                    reason="仅下调" if action.operation == "lower_only" else "设为目标值",
                    security=None,
                    previous_limit=action.previous_effective_pct,
                    applied_limit=action.applied_effective_pct,
                )
                if action.duration == "today":
                    today_limits[action.unit_id, source.trading_date] = decision
                yield decision
        for skip, (unit_id, security) in zip(payload.skips, payload.skip_targets, strict=True):
            reason = skip_reason(skip.reason)
            yield BacktestDecision(
                trading_date=source.trading_date,
                kind="blocked" if reason in POSITION_LIMIT_SKIP_REASONS else "skip",
                unit_id=unit_id,
                source=source,
                node_id=skip.node_id,
                reason=reason,
                security=security,
                previous_limit=None,
                applied_limit=None,
            )

    # 使用当日实际收盘基准，覆盖同日又调整了长期上限的情况。恢复发生在下一交易日盘前。
    for uid, snapshots in daily.items():
        for previous, current in pairwise(snapshots):
            origin = today_limits.get((uid, previous.trading_date))
            closing = previous.exposure
            if origin and closing.position_limit != closing.base_position_limit:
                yield replace(
                    origin,
                    trading_date=current.trading_date,
                    kind="reset",
                    reason="当日上限到期，盘前恢复基准",
                    previous_limit=closing.position_limit,
                    applied_limit=closing.base_position_limit,
                )


class BacktestService:
    """
    管理独立回测存储库上的多工作流异步回测生命周期、画布回放零重算转存、双层绩效指标与多报告对比查询。
    """

    def __init__(
        self,
        *,
        store: BacktestStore | None = None,
        directory: Path | None = None,
        synchronous: Literal["NORMAL", "OFF"] = "NORMAL",
        workflows: WorkflowService,
        watchlists: WatchlistService | None,
        formulas: Formulas,
        ledger: WorkbenchLedger,
        sources: Sources,
        market_history_cache: HistoricalMarketCache | None,
        clock: Clock,
        calendar: XshgCalendar | None = None,
        advice: AdviceService | AdviceRouter | None = None,
        on_change: Callable[[tuple[ChangeTopic, ...]], None] | None = None,
        max_workers: int = 2,
        matcher_factory: Callable[[BacktestMatchingConfig], HistoricalTickMatcher | None] | None = None,
    ) -> None:
        self._owns_store = store is None
        self._store = store if store is not None else BacktestStore(directory, synchronous=synchronous)
        self._workflows = workflows
        self._watchlists = watchlists
        self._formulas = formulas
        self._ledger = ledger
        self._sources = sources
        self._advice = advice
        self._market_cache = market_history_cache
        self._clock = clock
        self._calendar = calendar if calendar is not None else XshgCalendar()
        self._on_change = on_change
        self._matcher_factory = matcher_factory
        self._executor = ThreadPoolExecutor(max_workers=max(1, max_workers), thread_name_prefix="workbench-backtest")
        self._tasks_lock = Lock()
        self._promotion_lock = Lock()
        self._running_tasks: dict[str, _RunningTaskHandle] = {}
        self._shutdown_event = Event()
        self._closed = False

    def _notify_change(self) -> None:
        if self._on_change is not None and not self._shutdown_event.is_set():
            self._on_change(("backtests",))

    def _require_market_cache(self) -> HistoricalMarketCache:
        if self._market_cache is None:
            raise Rejected(Problem("unsupported", "当前工作台实例未挂载本地历史行情缓存服务"))
        return self._market_cache

    def recover_interrupted_on_startup(self) -> int:
        """
        工作台启动时收敛上次异常退出遗留的 `queued`/`running` 回测任务为 `interrupted`，保留已落盘进度摘要。
        """
        swept = self._store.sweep_unfinished_to_interrupted(ended_at=self._clock.now())
        if swept > 0:
            self._notify_change()
        return swept

    def request_shutdown(self) -> None:
        """
        发出非阻塞宿主关闭信号并取消尚未启动的排队任务，使底层插件排空能并发唤醒在途读取。
        """
        with self._tasks_lock:
            self._shutdown_event.set()
            handles = list(self._running_tasks.values())
        for handle in handles:
            if handle.future is not None:
                handle.future.cancel()
        self._executor.shutdown(wait=False, cancel_futures=True)

    def close(self) -> None:
        """
        通知后台异步回测执行器协作退出并等待活动线程收尾，不篡改未完成任务的持久化状态以便重启收敛为 `interrupted`。
        """
        with self._tasks_lock:
            if self._closed:
                return
            self._closed = True
            self._shutdown_event.set()
        self._executor.shutdown(wait=True, cancel_futures=True)
        if self._owns_store:
            self._store.close()

    @staticmethod
    def _normalize_selections(
        workflow_ids: Sequence[str],
        workflows: Sequence[BacktestWorkflowSelection],
    ) -> tuple[BacktestWorkflowSelection, ...]:
        seen: dict[str, BacktestWorkflowSelection] = {}
        for item in workflows:
            wid = item.workflow_id.strip()
            if not wid:
                continue
            seen[wid] = BacktestWorkflowSelection(workflow_id=wid, revision_id=item.revision_id)
        for raw_id in workflow_ids:
            wid = raw_id.strip()
            if wid and wid not in seen:
                seen[wid] = BacktestWorkflowSelection(workflow_id=wid, revision_id=None)
        if not seen:
            raise Rejected(Problem("invalid", "至少需要选择一张交易工作流", field="workflows"))
        return tuple(seen.values())

    @staticmethod
    def _normalize_manual_schedules(
        specs: Sequence[LockedWorkflowSpec],
        manual_schedules: Mapping[str, Sequence[str]] | None,
    ) -> tuple[dict[tuple[str, str], tuple[str, ...]], dict[str, tuple[str, ...]]]:
        if not manual_schedules:
            return {}, {}
        by_pair: dict[tuple[str, str], tuple[str, ...]] = {}
        by_key: dict[str, tuple[str, ...]] = {}
        wf_ids = {s.workflow_id for s in specs}
        manual_entries_by_id: dict[str, list[str]] = defaultdict(list)
        for spec in specs:
            for node in spec.graph.nodes:
                if (
                    node.enabled
                    and isinstance(node.config, TriggerNode)
                    and isinstance(node.config.schedule, ManualSchedule)
                ):
                    manual_entries_by_id[node.node_id].append(spec.workflow_id)

        for raw_key, raw_times in manual_schedules.items():
            times = tuple(t.strip() for t in raw_times if t and t.strip())
            if not times:
                continue
            if ":" in raw_key:
                wid, eid = raw_key.split(":", 1)
                if wid not in wf_ids:
                    raise Rejected(
                        Problem("invalid", f"手动触发配置指向了未入选的工作流 {wid}", field="manual_schedules")
                    )
                by_pair[(wid, eid)] = times
                by_key[f"{wid}:{eid}"] = times
            else:
                candidates = manual_entries_by_id.get(raw_key, [])
                if len(candidates) == 1:
                    wid = candidates[0]
                elif len(specs) == 1:
                    wid = specs[0].workflow_id
                else:
                    raise Rejected(
                        Problem(
                            "invalid",
                            f"多工作流回测中手动入口 {raw_key} 须以 workflow_id:entry_id 指定所属工作流",
                            field="manual_schedules",
                        )
                    )
                by_pair[(wid, raw_key)] = times
                by_key[f"{wid}:{raw_key}"] = times
        return by_pair, by_key

    def _resolve_locked_workflow_specs(
        self,
        selections: Sequence[BacktestWorkflowSelection],
    ) -> tuple[LockedWorkflowSpec, ...]:
        specs: list[LockedWorkflowSpec] = []
        for sel in selections:
            wf = self._workflows.get_workflow(sel.workflow_id)
            target_rev_id = sel.revision_id.strip() if sel.revision_id and sel.revision_id.strip() else wf.revision_id
            rev = self._workflows.get_revision(wf.workflow_id, target_rev_id)
            specs.append(
                LockedWorkflowSpec(
                    workflow_id=wf.workflow_id,
                    revision_id=rev.revision_id,
                    graph=copy.deepcopy(rev.graph),
                    workflow_name=wf.name,
                    source_kind="revision",
                )
            )
        return tuple(specs)

    def preview_config(
        self,
        *,
        workflow_ids: Sequence[str] = (),
        workflows: Sequence[BacktestWorkflowSelection] = (),
    ) -> BacktestConfigPreview:
        """
        提取所选工作流关联的全部回测单元默认本金与费用规则、手动触发入口、亚分钟合并提示及静态图校验问题。
        """
        selections = self._normalize_selections(workflow_ids, workflows)
        specs = self._resolve_locked_workflow_specs(selections)
        strategy_map = {(s.plugin_id, s.strategy_id): s for s in self._sources.strategies()}

        wf_previews: list[BacktestWorkflowPreview] = []
        manual_entries: list[BacktestManualEntryPreview] = []
        issues: list[Problem] = []
        referenced_uids: list[str] = []
        total_auto_triggers = 0

        with self._workflows.uow.read() as tx:
            for spec in specs:
                wid = spec.workflow_id
                wname = spec.workflow_name or wid
                g = spec.graph
                trig_count = 0
                auto_count = 0
                coalesced: list[CoalescedTriggerNotice] = []
                non_pit: list[str] = []

                for node in sorted(g.nodes, key=lambda n: n.node_id):
                    if not node.enabled:
                        continue
                    cfg = node.config
                    if isinstance(cfg, TriggerNode):
                        trig_count += 1
                        entry_label = node_display_name(node)
                        if isinstance(cfg.schedule, ManualSchedule):
                            manual_entries.append(
                                BacktestManualEntryPreview(
                                    workflow_id=wid,
                                    workflow_name=wname,
                                    entry_id=node.node_id,
                                    entry_name=entry_label,
                                )
                            )
                        else:
                            auto_count += 1
                            if isinstance(cfg.schedule, IntervalSchedule) and cfg.schedule.seconds < 60:
                                coalesced.append(
                                    CoalescedTriggerNotice(
                                        workflow_id=wid,
                                        node_id=node.node_id,
                                        entry_name=entry_label,
                                        original_seconds=cfg.schedule.seconds,
                                        coalesced_seconds=60,
                                    )
                                )
                    elif isinstance(cfg, SourceNode):
                        strat = strategy_map.get((cfg.plugin_id, cfg.strategy_id))
                        if strat is None:
                            issues.append(
                                Problem(
                                    "invalid",
                                    "来源策略不在目录中",
                                    workflow_id=wid,
                                    node_id=node.node_id,
                                    field="strategy_id",
                                )
                            )
                        elif not strat.point_in_time:
                            ref = f"{cfg.plugin_id}/{cfg.strategy_id}"
                            if ref not in non_pit:
                                non_pit.append(ref)

                total_auto_triggers += auto_count
                wf_previews.append(
                    BacktestWorkflowPreview(
                        workflow_id=wid,
                        workflow_name=wname,
                        revision_id=spec.revision_id,
                        trigger_count=trig_count,
                        auto_trigger_count=auto_count,
                        coalesced_triggers=tuple(coalesced),
                        non_pit_strategies=tuple(non_pit),
                    )
                )

                try:
                    steps = analyze(g)
                except Rejected as exc:
                    issues.append(replace(exc.problem, workflow_id=wid))
                    continue

                wf_uids: list[str] = []
                has_trade_or_cancel = False
                for step in steps:
                    n = step.node
                    if n.enabled and isinstance(n.config, (TradeNode, CancelNode, PositionLimitNode)):
                        has_trade_or_cancel = True
                    ids = tuple(u for u in unit_ids(n.config) if u.strip())
                    if ids:
                        found = {u.unit_id for u in self._ledger.units(tx, ids) if not u.archived}
                        if found != set(ids):
                            issues.append(
                                Problem("invalid", "交易单元不存在或已归档", wid, node_id=n.node_id, field="unit_ids")
                            )
                        for uid in ids:
                            if uid in found:
                                if uid not in wf_uids:
                                    wf_uids.append(uid)
                                if uid not in referenced_uids:
                                    referenced_uids.append(uid)
                    issues.extend(
                        Problem("invalid", "目标股票池不存在", wid, node_id=n.node_id, field="watchlist_id")
                        for wl_id in watchlist_ids(n.config)
                        if self._watchlists is None or not self._watchlists.exists(tx, wl_id)
                    )
                    for u in uses(n.config):
                        try:
                            self._formulas.validate_use(tx, u, step.context)
                        except Rejected as exc:
                            issues.append(replace(exc.problem, workflow_id=wid, node_id=n.node_id))

                if has_trade_or_cancel and not wf_uids:
                    issues.append(
                        Problem("invalid", "工作流中的交易或撤单节点缺少明确的交易单元归属", wid, field="unit_ids")
                    )

            formal_units = (
                {u.unit_id: u for u in self._ledger.units(tx, tuple(referenced_uids))} if referenced_uids else {}
            )
            try:
                account_fee: FeeRule | None = self._ledger.fee_rule(tx)
            except Rejected:
                account_fee = None

            unit_configs: list[BacktestUnitConfig] = []
            for uid in referenced_uids:
                u = formal_units.get(uid)
                if u is None:
                    continue
                if u.environment == "simulated":
                    cycles = self._ledger.cycles(tx, uid)
                    active_cycle = next((c for c in cycles if c.cycle_id == u.cycle_id), cycles[-1] if cycles else None)
                    default_cap = (
                        active_cycle.initial_cash
                        if active_cycle is not None and active_cycle.initial_cash > 0
                        else DEFAULT_VIRTUAL_UNIT_INITIAL_CAPITAL
                    )
                    default_fee = u.fee_rule if u.fee_rule is not None else (account_fee or DEFAULT_SIMULATION_FEE)
                else:
                    default_cap = DEFAULT_LIVE_UNIT_INITIAL_CAPITAL
                    default_fee = account_fee if account_fee is not None else DEFAULT_SIMULATION_FEE
                unit_configs.append(
                    BacktestUnitConfig(
                        unit_id=uid,
                        name=u.config.name,
                        source_environment=u.environment,
                        max_holdings=u.config.max_holdings,
                        max_single_position_pct=u.config.max_single_position_pct,
                        initial_capital=default_cap.quantize(CENT),
                        fee_rule=default_fee,
                        base_position_limit_pct=u.config.base_position_limit_pct,
                    )
                )

        return BacktestConfigPreview(
            workflows=tuple(wf_previews),
            units=tuple(unit_configs),
            manual_entries=tuple(manual_entries),
            has_auto_triggers=total_auto_triggers > 0,
            issues=tuple(issues),
        )

    def create_backtest(
        self,
        *,
        start_date: date,
        end_date: date,
        workflow_ids: Sequence[str] = (),
        workflows: Sequence[BacktestWorkflowSelection] = (),
        name: str | None = None,
        notes: str = "",
        benchmark: str | None = None,
        unit_overrides: Mapping[str, BacktestUnitOverride] | None = None,
        manual_schedules: Mapping[str, Sequence[str]] | None = None,
        matching: BacktestMatchingConfig | None = None,
        approximations: HistoricalApproximations | None = None,
        retain_all_node_traces: bool = False,
    ) -> BacktestReportSummary:
        """
        深拷贝锁定所选工作流修订、公式快照与回测单元参数，校验通过后提交后台异步回测任务并立即返回任务摘要。
        """
        if self._shutdown_event.is_set():
            raise Rejected(Problem("blocked", "工作台正在关闭，无法提交新的回测任务"))
        market_cache = self._require_market_cache()
        benchmark_sec = parse_benchmark_security(benchmark)
        selections = self._normalize_selections(workflow_ids, workflows)
        specs = self._resolve_locked_workflow_specs(selections)
        manual_by_pair, manual_by_key = self._normalize_manual_schedules(specs, manual_schedules)

        sources_backend: PointInTimeSourceBackend = SourcesBackendAdapter(self._sources)
        prepared = prepare_backtest_config(
            uow=self._workflows.uow,
            workflows=specs,
            formulas=self._formulas,
            ledger=self._ledger,
            watchlists=self._watchlists,
            sources=sources_backend,
            calendar=self._calendar,
            real_clock=self._clock,
            start_date=start_date,
            end_date=end_date,
            unit_overrides=unit_overrides,
            manual_schedules=manual_by_pair,
            matching=matching,
            approximations=approximations,
        )

        wf_metas = tuple(
            LockedBacktestWorkflowMeta(
                workflow_id=w.workflow_id,
                workflow_name=w.workflow_name or w.workflow_id,
                revision_id=w.revision_id,
                source_kind=w.source_kind,
            )
            for w in prepared.workflows
        )
        wf_snapshots = tuple(
            LockedBacktestWorkflowSnapshot(
                workflow_id=w.workflow_id,
                workflow_name=w.workflow_name or w.workflow_id,
                revision_id=w.revision_id,
                source_kind=w.source_kind,
                graph=w.graph,
            )
            for w in prepared.workflows
        )
        unique_formula_snaps = tuple({snap.snapshot_id: snap for snap in prepared.formula_snapshots.values()}.values())
        locked_config = LockedBacktestConfig(
            workflows=wf_metas,
            formula_snapshots=unique_formula_snaps,
            units=prepared.units,
            manual_schedules=manual_by_key,
            matching=prepared.matching,
            approximations=prepared.approximations,
            benchmark_security=benchmark_sec,
            retain_all_node_traces=retain_all_node_traces,
        )

        resolved_name = (
            name.strip()
            if name and name.strip()
            else f"{' + '.join(w.workflow_name for w in wf_metas)} ({start_date.isoformat()} ~ {end_date.isoformat()})"
        )
        report_id = f"bt-{uuid4().hex}"
        created_at = self._clock.now()
        total_init = sum((u.initial_capital for u in prepared.units), Decimal("0.00")).quantize(CENT)

        summary = self._store.create_task(
            report_id=report_id,
            name=resolved_name,
            notes=notes,
            origin="formal",
            status="queued",
            created_at=created_at,
            start_date=start_date,
            end_date=end_date,
            total_days=len(prepared.trading_days),
            initial_capital=total_init,
            locked_config=locked_config,
            locked_workflows=wf_snapshots,
        )
        self._notify_change()

        handle = _RunningTaskHandle(
            report_id=report_id,
            cancel_event=Event(),
        )
        with self._tasks_lock:
            handle.future = self._executor.submit(
                self._run_async_backtest,
                handle=handle,
                prepared=prepared,
                locked_config=locked_config,
                market_cache=market_cache,
            )
            self._running_tasks[report_id] = handle
        handle.future.add_done_callback(lambda _: self._forget_task(report_id))
        return summary

    def _forget_task(self, report_id: str) -> None:
        with self._tasks_lock:
            self._running_tasks.pop(report_id, None)

    def _on_worker_failure(self, report_id: str, handle: _RunningTaskHandle, failure: UntrustedFailure) -> None:
        if isinstance(failure, BacktestStoppedError):
            if handle.cancel_event.is_set() and not self._shutdown_event.is_set():
                self._store.mark_cancelled(report_id, ended_at=self._clock.now())
                self._notify_change()
            return
        if isinstance(failure, Rejected):
            if not self._shutdown_event.is_set():
                self._store.mark_failed(report_id, ended_at=self._clock.now(), problem=failure.problem)
                self._notify_change()
            return
        logger.exception("backtest.worker_failed", report_id=report_id)
        if not self._shutdown_event.is_set():
            self._store.mark_failed(
                report_id,
                ended_at=self._clock.now(),
                problem=Problem("read_failed", "历史回测后台任务执行异常终止"),
            )
            self._notify_change()

    def _run_async_backtest(
        self,
        *,
        handle: _RunningTaskHandle,
        prepared: PreparedBacktestConfig,
        locked_config: LockedBacktestConfig,
        market_cache: HistoricalMarketCache,
    ) -> None:
        report_id = handle.report_id
        with UntrustedBoundary(
            on_failure=lambda failure: self._on_worker_failure(report_id, handle, failure),
            catch_system_exit=False,
        ):
            if self._shutdown_event.is_set():
                return
            if handle.cancel_event.is_set():
                self._store.mark_cancelled(report_id, ended_at=self._clock.now())
                self._notify_change()
                return

            started_at = self._clock.now()
            if not self._store.mark_running(report_id, started_at=started_at):
                return
            self._notify_change()

            pinned_sources, pinned_market, pinned_advice, release_pins = pin_providers(
                self._sources, market_cache.market, self._advice
            )
            try:
                market_cache = market_cache.bound_to(pinned_market)
                sources_backend: PointInTimeSourceBackend = SourcesBackendAdapter(pinned_sources)
                matcher = self._matcher_factory(prepared.matching) if self._matcher_factory is not None else None

                def _should_stop() -> bool:
                    return handle.cancel_event.is_set() or self._shutdown_event.is_set()

                def _on_day_completed(
                    trading_date: date,
                    completed_days: int,
                    total_days: int,
                    run_count: int,
                    order_count: int,
                    fill_count: int,
                ) -> None:
                    if _should_stop():
                        return
                    if self._store.update_progress(
                        report_id,
                        current_trading_date=trading_date,
                        completed_days=completed_days,
                        total_days=total_days,
                        run_count=run_count,
                        order_count=order_count,
                        fill_count=fill_count,
                    ):
                        self._notify_change()

                runner = BacktestRunner(
                    prepared,
                    market_cache=market_cache,
                    sources_backend=sources_backend,
                    formulas=self._formulas,
                    calendar=self._calendar,
                    matcher=matcher,
                    retain_all_node_traces=locked_config.retain_all_node_traces,
                    should_stop=_should_stop,
                    on_day_completed=_on_day_completed,
                    advice=pinned_advice,
                )
                artifact = runner.run()
                if self._shutdown_event.is_set():
                    return
                if handle.cancel_event.is_set():
                    self._store.mark_cancelled(report_id, ended_at=self._clock.now())
                    self._notify_change()
                    return

                self._persist_completed_artifact(
                    report_id=report_id,
                    artifact=artifact,
                    locked_config=locked_config,
                    market_cache=market_cache,
                    started_at=started_at,
                    ended_at=self._clock.now(),
                    promotion_receipt_key=None,
                )
                self._notify_change()
            finally:
                release_pins()

    def _persist_completed_artifact(
        self,
        *,
        report_id: str,
        artifact: BacktestRunArtifact,
        locked_config: LockedBacktestConfig,
        market_cache: HistoricalMarketCache | None,
        started_at: datetime,
        ended_at: datetime,
        promotion_receipt_key: str | None,
    ) -> BacktestReportSummary:
        daily_by_scope: dict[str, Sequence[BacktestDailySnapshot]] = {"portfolio": artifact.portfolio_daily_snapshots}
        for us in artifact.unit_summaries:
            daily_by_scope[us.config.unit_id] = us.daily_snapshots

        terminal_holdings_by_unit: dict[str, Sequence[BacktestHoldingSummary]] = {
            uid: holdings for uid, holdings in artifact.terminal_holdings_by_unit.items()
        }
        unsettled_by_unit: dict[str, Sequence[UnsettledHoldingWarning]] = {
            uid: warnings for uid, warnings in artifact.unsettled_holdings_by_unit.items()
        }

        order_records = artifact.order_records
        fills = artifact.fills
        cancels = artifact.cancels
        dividends = artifact.dividends
        daily_positions = artifact.daily_positions
        booked_by_order = {
            rec.order_id: tuple(artifact.booked_fills_by_order.get(rec.order_id, ())) for rec in order_records
        }

        wf_names = {w.workflow_id: w.workflow_name for w in locked_config.workflows}
        by_entry: defaultdict[tuple[str, str], list[BacktestRoundSummary]] = defaultdict(list)
        entry_skips: defaultdict[tuple[str, str], Counter[str]] = defaultdict(Counter)
        round_bundles: list[StoredRoundBundle] = []
        for trace in artifact.rounds:
            s = trace.summary
            detail_state = detail_state_for_round(
                s.has_trade_action,
                locked_config.retain_all_node_traces,
                has_planning_skip=s.skip_count > 0,
            )
            round_summary = BacktestRoundSummary(
                run_id=s.run_id,
                sequence=s.sequence,
                workflow_id=s.workflow_id,
                workflow_name=wf_names.get(s.workflow_id, s.workflow_id),
                revision_id=s.revision_id,
                trading_date=s.trading_date,
                virtual_time=s.virtual_time,
                entry_id=s.entry_id,
                entry_name=s.entry_name,
                trigger_kind=s.trigger_kind,
                status=s.status,
                plan_count=s.plan_count,
                submitted_order_count=s.submitted_order_count,
                skip_count=s.skip_count,
                cancel_request_count=s.cancel_request_count,
                watchlist_change_count=s.watchlist_change_count,
                has_trade_action=s.has_trade_action,
                trace_detail_state=detail_state,
                problem=s.problem,
                issue_node_count=issue_node_count(trace.node_results),
            )
            by_entry[s.workflow_id, s.entry_id].append(round_summary)
            entry_skips[s.workflow_id, s.entry_id].update(skip_reason(skip.reason) for skip in trace.trace_skips)
            payload = StoredRoundPayload(
                run=trace.run,
                trigger_kind=s.trigger_kind,
                snapshot_ids=tuple(snap.snapshot_id for snap in trace.formula_snapshots),
                node_results=trace.node_results,
                plans=trace.plans,
                skips=trace.trace_skips,
                skip_targets=tuple((intent.position.unit_id, intent.position.security) for intent, _ in trace.skips),
                order_ids=trace.order_ids,
                cancels=trace.cancels,
                watchlist_diffs=trace.watchlist_diffs,
            )
            port_members = (
                {k: (d.delivered, d.skipped) for k, d in trace.port_deliveries.items()}
                if detail_state == "available"
                else {}
            )
            round_bundles.append(StoredRoundBundle(summary=round_summary, payload=payload, port_members=port_members))

        activity = tuple(
            BacktestEntryActivity(
                workflow_id=workflow_id,
                workflow_name=rows[0].workflow_name,
                entry_id=entry_id,
                entry_name=rows[0].entry_name,
                runs=len(rows),
                timeouts=sum(row.status == "timed_out" for row in rows),
                plans=sum(row.plan_count for row in rows),
                skips=sum(row.skip_count for row in rows),
                skip_reasons=top_skip_reasons(entry_skips[workflow_id, entry_id]),
                skip_runs=sum(row.skip_count > 0 for row in rows),
                submitted=sum(row.submitted_order_count for row in rows),
                detail_runs=sum(row.trace_detail_state == "available" for row in rows),
            )
            for (workflow_id, entry_id), rows in by_entry.items()
        )
        valuation_at = artifact.prepared.virtual_ceiling or datetime.combine(
            artifact.prepared.trading_days[-1], CLOSE_AUCTION_TIME, BEIJING
        )
        bench_nav, bench_avail, carried_days = load_benchmark_nav_series(
            market_cache,
            locked_config.benchmark_security,
            artifact.prepared.trading_days,
            valuation_at,
        )
        total_init = sum((u.initial_capital for u in locked_config.units), Decimal("0.00")).quantize(CENT)
        fee_rules_by_unit = {u.unit_id: u.fee_rule for u in locked_config.units}
        portfolio_perf = compute_scope_performance(
            scope_id="portfolio",
            name="组合汇总",
            initial_capital=total_init,
            daily_snapshots=artifact.portfolio_daily_snapshots,
            complete_through=closed_session_cutoff(valuation_at),
            benchmark_nav_by_day=bench_nav,
            benchmark_available=bench_avail,
            orders=order_records,
            fills=fills,
            dividends=dividends,
            fee_rules_by_unit=fee_rules_by_unit,
        )

        completed = self._store.complete_report(
            report_id,
            started_at=started_at,
            ended_at=ended_at,
            assumptions=replace(artifact.assumptions, entry_activity=activity),
            benchmark=StoredBenchmark(valuation_at, bench_nav, bench_avail, carried_days),
            ending_equity=portfolio_perf.ending_equity,
            ending_nav=portfolio_perf.ending_nav,
            total_return=portfolio_perf.metrics.total_return,
            cagr=portfolio_perf.metrics.cagr,
            max_drawdown=portfolio_perf.metrics.max_drawdown,
            sharpe_ratio=portfolio_perf.metrics.sharpe_ratio,
            excess_return=portfolio_perf.metrics.excess_return,
            daily_snapshots_by_scope=daily_by_scope,
            daily_positions=daily_positions,
            orders=order_records,
            booked_fills_by_order=booked_by_order,
            fills=fills,
            cancels=cancels,
            dividends=dividends,
            rounds=round_bundles,
            decisions=_report_decisions(round_bundles, daily_by_scope),
            terminal_holdings_by_unit=terminal_holdings_by_unit,
            unsettled_holdings_by_unit=unsettled_by_unit,
            promotion_receipt_key=promotion_receipt_key,
        )
        assert completed is not None
        return completed

    def promote_canvas_replay(
        self,
        *,
        replay_manager: CanvasReplayManager,
        workflow_id: str,
        session_id: str,
        idempotency_key: str,
        name: str | None = None,
        notes: str = "",
        benchmark: str | None = None,
    ) -> BacktestReportSummary:
        """
        将内存中的画布回放会话基于其不可变 BacktestRunArtifact 零重算转存为正式回测报告。
        """
        receipt_key = f"{workflow_id}:{session_id}:{idempotency_key}"
        with self._promotion_lock:
            existing_id = self._store.find_promoted_report_id(receipt_key)
            if existing_id is not None:
                existing_summary = self._store.get_summary(existing_id)
                if existing_summary is not None:
                    return existing_summary

            session = replay_manager.get_session(workflow_id, session_id)
            artifact = session.artifact
            prepared = artifact.prepared
            bench_sec = parse_benchmark_security(benchmark)

            wf_metas = tuple(
                LockedBacktestWorkflowMeta(
                    workflow_id=w.workflow_id,
                    workflow_name=w.workflow_name or w.workflow_id,
                    revision_id=w.revision_id,
                    source_kind=session.summary.source_kind,
                )
                for w in prepared.workflows
            )
            wf_snapshots = tuple(
                LockedBacktestWorkflowSnapshot(
                    workflow_id=w.workflow_id,
                    workflow_name=w.workflow_name or w.workflow_id,
                    revision_id=w.revision_id,
                    source_kind=session.summary.source_kind,
                    graph=copy.deepcopy(w.graph),
                )
                for w in prepared.workflows
            )
            unique_formula_snaps = tuple(
                {snap.snapshot_id: snap for snap in prepared.formula_snapshots.values()}.values()
            )
            locked_config = LockedBacktestConfig(
                workflows=wf_metas,
                formula_snapshots=unique_formula_snaps,
                units=prepared.units,
                manual_schedules=dict(session.manual_schedules),
                matching=prepared.matching,
                approximations=prepared.approximations,
                benchmark_security=bench_sec,
                retain_all_node_traces=True,
            )

            wf_label = wf_metas[0].workflow_name if wf_metas else workflow_id
            resolved_name = (
                name.strip()
                if name and name.strip()
                else f"画布回放转存 · {wf_label} ({session.summary.start_date.isoformat()} ~ {session.summary.end_date.isoformat()})"
            )
            report_id = f"bt-{uuid4().hex}"
            now = self._clock.now()
            total_init = sum((u.initial_capital for u in prepared.units), Decimal("0.00")).quantize(CENT)

            self._store.create_task(
                report_id=report_id,
                name=resolved_name,
                notes=notes,
                origin="canvas_replay",
                status="running",
                created_at=now,
                start_date=session.summary.start_date,
                end_date=session.summary.end_date,
                total_days=len(prepared.trading_days),
                initial_capital=total_init,
                locked_config=locked_config,
                locked_workflows=wf_snapshots,
            )
            completed = self._persist_completed_artifact(
                report_id=report_id,
                artifact=artifact,
                locked_config=locked_config,
                market_cache=self._market_cache,
                started_at=session.summary.created_at,
                ended_at=now,
                promotion_receipt_key=receipt_key,
            )
            self._notify_change()
            return completed

    def list_reports(
        self,
        *,
        statuses: Sequence[BacktestTaskStatus] | None = None,
        workflow_id: str | None = None,
        query: str | None = None,
        sort: BacktestReportSortKey = "created_at",
        order: SortOrder = "desc",
        offset: int = 0,
        limit: int = 50,
    ) -> Page[BacktestReportSummary]:
        """
        分页查询运行中与历史回测报告摘要列表。
        """
        return self._store.list_summaries(
            statuses=statuses,
            workflow_id=workflow_id,
            query=query,
            sort=sort,
            order=order,
            offset=offset,
            limit=limit,
            refreshed_at=self._clock.now(),
        )

    def _require_summary(self, report_id: str) -> BacktestReportSummary:
        summary = self._store.get_summary(report_id)
        if summary is None:
            raise Rejected(Problem("not_found", f"回测报告 {report_id} 不存在"))
        return summary

    def cancel_backtest(self, report_id: str) -> BacktestReportSummary:
        """
        协作取消正在排队或运行中的异步回测任务，立即标记 `cancelled` 并保留已完成交易日进度。
        """
        summary = self._require_summary(report_id)
        if summary.status == "cancelled":
            return summary
        if summary.status in ("completed", "failed", "interrupted"):
            raise Rejected(Problem("blocked", f"回测任务已处于终态（{summary.status}），无法取消"))

        with self._tasks_lock:
            handle = self._running_tasks.get(report_id)
            if handle is not None:
                handle.cancel_event.set()
        if handle is not None and handle.future is not None:
            handle.future.cancel()

        updated = self._store.mark_cancelled(report_id, ended_at=self._clock.now())
        assert updated is not None
        self._notify_change()
        return updated

    def update_report(
        self,
        report_id: str,
        *,
        name: str | None = None,
        notes: str | None = None,
    ) -> BacktestReportSummary:
        """
        重命名回测报告或修改报告备注。
        """
        if name is not None and not name.strip():
            raise Rejected(Problem("invalid", "回测报告名称不能为空", field="name"))
        updated = self._store.update_metadata(report_id, name=name, notes=notes)
        if updated is None:
            raise Rejected(Problem("not_found", f"回测报告 {report_id} 不存在"))
        self._notify_change()
        return updated

    def delete_report(self, report_id: str) -> BacktestDeleteResult:
        """
        删除已结束的历史回测报告；运行中的任务须先取消后再删除。
        """
        summary = self._require_summary(report_id)
        if summary.status in ("queued", "running"):
            with self._tasks_lock:
                is_live = report_id in self._running_tasks
            if is_live:
                raise Rejected(Problem("blocked", "回测任务正在运行中，请先取消任务后再删除"))
        deleted = self._store.delete_report(report_id)
        if not deleted:
            raise Rejected(Problem("not_found", f"回测报告 {report_id} 不存在"))
        self._notify_change()
        return BacktestDeleteResult(report_id=report_id, deleted=True)

    @staticmethod
    def _valuation_at(core: StoredReportCore) -> datetime:
        if core.benchmark is not None:
            return core.benchmark.valuation_at
        return core.summary.started_at or core.summary.created_at

    def _report_benchmark(self, core: StoredReportCore, security: Security) -> StoredBenchmark:
        if core.benchmark is not None and security == core.locked_config.benchmark_security:
            return core.benchmark
        trading_days = tuple(s.trading_date for s in core.daily_snapshots_by_scope.get("portfolio", ()))
        valuation_at = self._valuation_at(core)
        nav, available, carried_days = load_benchmark_nav_series(
            self._market_cache, security, trading_days, valuation_at
        )
        return StoredBenchmark(valuation_at, nav, available, carried_days)

    @staticmethod
    def _workflow_display_maps(
        locked_workflows: Sequence[LockedBacktestWorkflowSnapshot],
        workflow_metas: Sequence[LockedBacktestWorkflowMeta] = (),
    ) -> tuple[dict[tuple[str, str], str], dict[str, str]]:
        node_names: dict[tuple[str, str], str] = {}
        workflow_names: dict[str, str] = {meta.workflow_id: meta.workflow_name for meta in workflow_metas}
        for wf in locked_workflows:
            if wf.workflow_name:
                workflow_names[wf.workflow_id] = wf.workflow_name
            for node in wf.graph.nodes:
                node_names[wf.workflow_id, node.node_id] = node_display_name(node)
        return node_names, workflow_names

    @staticmethod
    def _scope_performance(
        core: StoredReportCore, benchmark: StoredBenchmark, unit: BacktestUnitConfig | None = None
    ) -> tuple[BacktestScopePerformance, ScopeLedger]:
        scope_id = unit.unit_id if unit else "portfolio"
        units = (unit,) if unit else core.locked_config.units
        snapshots = core.daily_snapshots_by_scope.get(scope_id, ())
        orders = core.orders
        fills = core.fills
        dividends = core.dividends
        if unit:
            orders = tuple(o for o in orders if o.unit_id == scope_id)
            fills = tuple(f for f in fills if f.position.unit_id == scope_id)
            dividends = tuple(d for d in dividends if d.unit_id == scope_id)
        node_names, workflow_names = BacktestService._workflow_display_maps(
            core.locked_workflows, core.locked_config.workflows
        )
        performance = compute_scope_performance(
            scope_id=scope_id,
            name=unit.name if unit else "组合汇总",
            unit_config=unit,
            initial_capital=sum((u.initial_capital for u in units), Decimal("0.00")).quantize(CENT),
            daily_snapshots=snapshots,
            complete_through=closed_session_cutoff(benchmark.valuation_at),
            benchmark_nav_by_day=benchmark.nav_by_day,
            benchmark_available=benchmark.available,
            orders=orders,
            fills=fills,
            dividends=dividends,
            fee_rules_by_unit={u.unit_id: u.fee_rule for u in units},
            holdings=tuple(h for u in units for h in core.terminal_holdings_by_unit.get(u.unit_id, ())),
            unsettled_holdings=tuple(w for u in units for w in core.unsettled_holdings_by_unit.get(u.unit_id, ())),
            node_names=node_names,
            workflow_names=workflow_names,
        )
        return performance, (snapshots, orders, fills, dividends)

    def get_report_detail(
        self,
        report_id: str,
        *,
        benchmark: str | None = None,
    ) -> BacktestReportDetail:
        """
        查询单份回测报告完整详情，支持通过 `benchmark` 动态切换对比基准指数或场内 ETF 并即时重算双层超额指标。
        """
        core = self._store.load_report_core(report_id)
        if core is None:
            raise Rejected(Problem("not_found", f"回测报告 {report_id} 不存在"))
        bench_sec = (
            parse_benchmark_security(benchmark)
            if benchmark is not None and benchmark.strip()
            else core.locked_config.benchmark_security
        )
        if core.summary.status != "completed":
            return BacktestReportDetail(
                summary=core.summary,
                locked_config=core.locked_config,
                assumptions=core.assumptions,
                benchmark_security=bench_sec,
                benchmark_available=False,
                benchmark_carried_days=(),
                intraday_cutoff=None,
                portfolio=None,
                units=(),
                ledger_totals=core.ledger_totals,
            )

        report_benchmark = self._report_benchmark(core, bench_sec)
        portfolio_perf, _ = self._scope_performance(core, report_benchmark)
        unit_perfs = tuple(self._scope_performance(core, report_benchmark, u)[0] for u in core.locked_config.units)
        valuation_at = report_benchmark.valuation_at.astimezone(BEIJING)
        return BacktestReportDetail(
            summary=core.summary,
            locked_config=core.locked_config,
            assumptions=core.assumptions,
            benchmark_security=bench_sec,
            benchmark_available=report_benchmark.available,
            benchmark_carried_days=report_benchmark.carried_days,
            intraday_cutoff=valuation_at if valuation_at.time() < CLOSE_AUCTION_TIME else None,
            portfolio=portfolio_perf,
            units=unit_perfs,
            ledger_totals=core.ledger_totals,
        )

    def compare_reports(
        self,
        *,
        report_ids: Sequence[str] | None = None,
        targets: Sequence[BacktestComparisonTarget] | None = None,
        benchmark: str | None = None,
    ) -> BacktestComparisonResponse:
        """
        按请求顺序比较 2 至 5 个组合或单元，复用同一报告的锁定数据和基准。
        """
        if report_ids is not None and targets is not None:
            raise Rejected(Problem("invalid", "请仅指定一组对比对象", field="targets"))
        if targets is None:
            unique_ids = dict.fromkeys(rid.strip() for rid in report_ids or () if rid.strip())
            targets = tuple(BacktestComparisonTarget(rid) for rid in unique_ids)
        if not 2 <= len(targets) <= 5 or len(set(targets)) != len(targets):
            field = "report_ids" if report_ids is not None else "targets"
            raise Rejected(Problem("invalid", "请选择 2 至 5 个不同的组合或单元", field=field))

        cores: dict[str, StoredReportCore] = {}
        for target in targets:
            if target.report_id in cores:
                continue
            core = self._store.load_report_core(target.report_id)
            if core is None:
                raise Rejected(Problem("not_found", f"回测报告 {target.report_id} 不存在"))
            if core.summary.status != "completed":
                raise Rejected(Problem("blocked", f"回测报告 {target.report_id} 尚未完成（{core.summary.status}）"))
            cores[target.report_id] = core

        bench_sec = (
            parse_benchmark_security(benchmark)
            if benchmark is not None and benchmark.strip()
            else cores[targets[0].report_id].locked_config.benchmark_security
        )
        benchmarks = {rid: self._report_benchmark(core, bench_sec) for rid, core in cores.items()}
        bundles = []
        ledgers: dict[str, ScopeLedger] = {}
        all_days_set: set[date] = set()
        for target in targets:
            core = cores[target.report_id]
            unit = None
            if target.scope_id != "portfolio":
                unit = next((u for u in core.locked_config.units if u.unit_id == target.scope_id), None)
                if unit is None:
                    raise Rejected(
                        Problem("invalid", f"报告「{core.summary.name}」中没有所选回测单元", field="targets")
                    )
            perf, ledger = self._scope_performance(core, benchmarks[target.report_id], unit)
            bundles.append((core.summary, core.locked_config, core.assumptions, perf))
            ledgers[target.comparison_id] = ledger
            all_days_set.update(point.trading_date for point in perf.equity_curve)

        aligned_days = tuple(sorted(all_days_set))
        reference = min(
            (
                core
                for core in cores.values()
                if aligned_days
                and core.daily_snapshots_by_scope.get("portfolio")
                and core.daily_snapshots_by_scope["portfolio"][-1].trading_date == aligned_days[-1]
            ),
            key=self._valuation_at,
            default=cores[targets[0].report_id],
        )
        reference_days = tuple(s.trading_date for s in reference.daily_snapshots_by_scope.get("portfolio", ()))
        if aligned_days == reference_days:
            aligned = benchmarks[reference.summary.report_id]
            aligned_bench_nav, aligned_bench_avail = aligned.nav_by_day, aligned.available
        else:
            aligned_bench_nav, aligned_bench_avail, _ = load_benchmark_nav_series(
                self._market_cache,
                bench_sec,
                aligned_days,
                self._valuation_at(reference),
            )
        return build_comparison_response(
            benchmark_security=bench_sec,
            aligned_benchmark_nav=aligned_bench_nav,
            aligned_benchmark_available=aligned_bench_avail,
            report_bundles=bundles,
            valuation_at=min(b.valuation_at for b in benchmarks.values()),
            report_ledgers=ledgers,
        )

    def get_attribution(
        self,
        report_id: str,
        *,
        unit_id: str | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> BacktestAttribution:
        """
        按所选视角的实际交易日核算区间盈亏，期初取首个入选交易日前一收盘。
        """
        summary = self._require_summary(report_id)
        if summary.status != "completed":
            raise Rejected(Problem("blocked", "报告完成后可查询收益归因"))
        if unit_id == "portfolio":
            raise Rejected(Problem("invalid", "组合视角请省略单元参数", field="unit_id"))
        interval = self._store.load_interval(
            report_id, unit_id, start_date or summary.start_date, end_date or summary.end_date
        )
        if interval is None:
            raise Rejected(Problem("invalid", "所选单元和区间没有报告交易日"))
        node_names, workflow_names = self._workflow_display_maps(interval.locked_workflows, summary.workflows)
        return attribution(
            interval.first.trading_date,
            interval.last.trading_date,
            interval.first.total_equity - interval.first.daily_pnl,
            interval.last.total_equity,
            interval.unit_ids,
            interval.positions,
            interval.fills,
            interval.dividends,
            node_names=node_names,
            workflow_names=workflow_names,
        )

    def list_orders(
        self,
        report_id: str,
        *,
        unit_id: str | None = None,
        trading_date: date | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        symbol: str | None = None,
        side: Side | None = None,
        termination: OrderTermination | None = None,
        order: SortOrder = "asc",
        offset: int = 0,
        limit: int = 50,
    ) -> Page[BacktestOrderRecord]:
        """
        分页查询指定回测报告的委托明细账本。
        """
        self._require_summary(report_id)
        return self._store.query_orders(
            report_id,
            unit_id=unit_id,
            trading_date=trading_date,
            start_date=start_date,
            end_date=end_date,
            symbol=symbol,
            side=side,
            termination=termination,
            order=order,
            offset=offset,
            limit=limit,
            refreshed_at=self._clock.now(),
        )

    def list_fills(
        self,
        report_id: str,
        *,
        unit_id: str | None = None,
        trading_date: date | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        symbol: str | None = None,
        side: Side | None = None,
        order: SortOrder = "asc",
        offset: int = 0,
        limit: int = 50,
    ) -> Page[BacktestFillRecord]:
        """
        分页查询指定回测报告的成交明细账本。
        """
        self._require_summary(report_id)
        return self._store.query_fills(
            report_id,
            unit_id=unit_id,
            trading_date=trading_date,
            start_date=start_date,
            end_date=end_date,
            symbol=symbol,
            side=side,
            order=order,
            offset=offset,
            limit=limit,
            refreshed_at=self._clock.now(),
        )

    def list_cancels(
        self,
        report_id: str,
        *,
        unit_id: str | None = None,
        trading_date: date | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        symbol: str | None = None,
        order: SortOrder = "asc",
        offset: int = 0,
        limit: int = 50,
    ) -> Page[ReplayCancelRecord]:
        """
        分页查询指定回测报告的撤单动作记录。
        """
        self._require_summary(report_id)
        return self._store.query_cancels(
            report_id,
            unit_id=unit_id,
            trading_date=trading_date,
            start_date=start_date,
            end_date=end_date,
            symbol=symbol,
            order=order,
            offset=offset,
            limit=limit,
            refreshed_at=self._clock.now(),
        )

    def list_dividends(
        self,
        report_id: str,
        *,
        unit_id: str | None = None,
        trading_date: date | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        symbol: str | None = None,
        order: SortOrder = "asc",
        offset: int = 0,
        limit: int = 50,
    ) -> Page[BacktestDividendRecord]:
        """
        分页查询指定回测报告的除权派息与送转股流水。
        """
        self._require_summary(report_id)
        return self._store.query_dividends(
            report_id,
            unit_id=unit_id,
            trading_date=trading_date,
            start_date=start_date,
            end_date=end_date,
            symbol=symbol,
            order=order,
            offset=offset,
            limit=limit,
            refreshed_at=self._clock.now(),
        )

    def list_daily_positions(
        self,
        report_id: str,
        *,
        unit_id: str | None = None,
        trading_date: date | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        symbol: str | None = None,
        order: SortOrder = "asc",
        offset: int = 0,
        limit: int = 50,
    ) -> Page[BacktestDailyPosition]:
        """
        分页查询指定回测报告的每日收盘持仓快照。
        """
        self._require_summary(report_id)
        return self._store.query_daily_positions(
            report_id,
            unit_id=unit_id,
            trading_date=trading_date,
            start_date=start_date,
            end_date=end_date,
            symbol=symbol,
            order=order,
            offset=offset,
            limit=limit,
            refreshed_at=self._clock.now(),
        )

    def list_decisions(
        self,
        report_id: str,
        *,
        category: BacktestDecisionCategory,
        reason: str | None = None,
        workflow_id: str | None = None,
        entry_id: str | None = None,
        unit_id: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> Page[BacktestDecision]:
        """
        分页查询指定回测报告的规划跳过和仓位调整记录。
        """
        self._require_summary(report_id)
        return self._store.query_decisions(
            report_id,
            category=category,
            reason=reason,
            workflow_id=workflow_id,
            entry_id=entry_id,
            unit_id=unit_id,
            offset=offset,
            limit=limit,
            refreshed_at=self._clock.now(),
        )

    def list_rounds(
        self,
        report_id: str,
        *,
        trading_date: date | None = None,
        run_id: str | None = None,
        workflow_id: str | None = None,
        entry_id: str | None = None,
        has_trade_action: bool | None = None,
        has_issue: bool | None = None,
        order: SortOrder = "asc",
        offset: int = 0,
        limit: int = 50,
    ) -> Page[BacktestRoundSummary]:
        """
        分页查询指定回测报告的运行轮次摘要列表。
        """
        self._require_summary(report_id)
        return self._store.query_rounds(
            report_id,
            trading_date=trading_date,
            run_id=run_id,
            workflow_id=workflow_id,
            entry_id=entry_id,
            has_trade_action=has_trade_action,
            has_issue=has_issue,
            order=order,
            offset=offset,
            limit=limit,
            refreshed_at=self._clock.now(),
        )

    def _require_round_bundle(
        self,
        report_id: str,
        run_id: str,
    ) -> tuple[
        LockedBacktestConfig,
        LockedBacktestWorkflowSnapshot,
        tuple[FormulaSnapshot, ...],
        BacktestRoundSummary,
        StoredRoundPayload,
        tuple[BacktestOrderRecord, ...],
        tuple[BookedFill, ...],
    ]:
        self._require_summary(report_id)
        loaded = self._store.load_round_detail(report_id, run_id)
        if loaded is None:
            raise Rejected(Problem("not_found", f"未在回测报告 {report_id} 中找到轮次 {run_id}"))
        locked_cfg, locked_wfs, summary, payload, order_records, booked_fills = loaded
        wf_snap = next((w for w in locked_wfs if w.workflow_id == summary.workflow_id), None)
        if wf_snap is None:
            raise Rejected(
                Problem("read_failed", f"回测报告 {report_id} 缺少工作流 {summary.workflow_id} 的锁定画布快照")
            )
        snaps_by_id = {s.snapshot_id: s for s in locked_cfg.formula_snapshots}
        if payload.snapshot_ids:
            round_snaps = tuple(snaps_by_id[sid] for sid in payload.snapshot_ids if sid in snaps_by_id)
        else:
            round_snaps = ()
        return locked_cfg, wf_snap, round_snaps, summary, payload, order_records, booked_fills

    def get_run_detail(self, report_id: str, run_id: str) -> BacktestRunDetail:
        """
        查询回测报告单轮完整复盘详情（含当时锁定的只读工作流画布图、轮次公式快照、各节点计数与交易裁决依据）。
        """
        _cfg, wf_snap, round_snaps, summary, payload, order_records, booked_fills = self._require_round_bundle(
            report_id, run_id
        )
        notice = _SUMMARY_ONLY_NOTICE if summary.trace_detail_state == "summary_only" else None
        return BacktestRunDetail(
            report_id=report_id,
            workflow_id=summary.workflow_id,
            workflow_name=wf_snap.workflow_name,
            revision_id=summary.revision_id,
            source_kind=wf_snap.source_kind,
            trace_detail_state=summary.trace_detail_state,
            trace_detail_notice=notice,
            run=payload.run,
            trigger_kind=payload.trigger_kind,
            graph=wf_snap.graph,
            formula_snapshots=round_snaps,
            node_results=payload.node_results,
            plans=payload.plans,
            skips=payload.skips,
            orders=tuple(rec.order for rec in order_records),
            fills=booked_fills,
            cancels=payload.cancels,
            watchlist_diffs=payload.watchlist_diffs,
        )

    def port_result(self, report_id: str, run_id: str, node_id: str, port_id: str) -> PortResult:
        """
        查询回测报告单轮指定节点输出端口的执行结果摘要（无交易轮次在 `summary_only` 状态下同样可用）。
        """
        _, _, _, _, payload, _, _ = self._require_round_bundle(report_id, run_id)
        for nr in payload.node_results:
            if nr.node_id == node_id:
                for pr in nr.ports:
                    if pr.port_id == port_id:
                        return pr
        raise Rejected(Problem("not_found", "未找到指定出口结果", node_id=node_id, port_id=port_id))

    def port_members(
        self,
        report_id: str,
        run_id: str,
        node_id: str,
        port_id: str,
        *,
        order: SortOrder = "asc",
        offset: int = 0,
        limit: int = 50,
        skipped: bool = False,
    ) -> Page[Member]:
        """
        分页查询回测报告单轮指定节点输出端口的有效成员或跳过成员；`summary_only` 轮次返回空页。
        """
        _, _, _, summary, payload, _, _ = self._require_round_bundle(report_id, run_id)
        node_res = next((nr for nr in payload.node_results if nr.node_id == node_id), None)
        if node_res is None:
            raise Rejected(Problem("not_found", "未找到指定节点结果", node_id=node_id, port_id=port_id))
        port_exists = any(p.port_id == port_id for p in node_res.ports)
        if port_exists:
            target_port = port_id
        elif not node_res.ports and port_id in ("", "out"):
            target_port = ""
        else:
            raise Rejected(Problem("not_found", "未找到指定出口结果", node_id=node_id, port_id=port_id))

        now = self._clock.now()
        if summary.trace_detail_state != "available":
            return Page(items=(), total=0, refreshed_at=now)
        delivered, skipped_items = self._store.load_round_port_members(report_id, run_id, node_id, target_port)
        items = skipped_items if skipped else delivered
        ordered = items[::-1] if order == "desc" else items
        return Page(items=ordered[offset : offset + limit], total=len(items), refreshed_at=now)

    def trace_run_stock(self, report_id: str, run_id: str, query: str) -> RunStockTrace:
        """
        在回测报告单轮锁定画布上按证券代码或简称检索流向路径与各回测单元交易证据；
        对未保留普通逐股明细的无交易轮次返回 `detail_state = "pruned"` 与各节点出口计数摘要。
        """
        normalized = query.strip()
        if not normalized:
            raise Rejected(Problem("invalid", "请输入证券代码或简称进行追溯", field="query"))

        _, wf_snap, round_snaps, summary, payload, order_records, booked_fills = self._require_round_bundle(
            report_id, run_id
        )
        if summary.trace_detail_state != "available":
            nodes_by_id = {n.node_id: n for n in wf_snap.graph.nodes}
            results_by_node = {r.node_id: r for r in payload.node_results}
            node_counts: list[TraceNodeSummary] = []
            for nid in payload.run.node_ids:
                res = results_by_node.get(nid)
                node = nodes_by_id.get(nid)
                if res is None or node is None:
                    continue
                node_counts.append(
                    TraceNodeSummary(
                        node_id=nid,
                        node_name=node_display_name(node),
                        node_kind=node.config.kind,
                        result_id=res.result_id,
                        status=res.status,
                        input_total=res.input_total,
                        total=res.total,
                        skipped_total=res.skipped_total,
                        ports=res.ports,
                        set_stats=res.set_stats,
                        inputs=res.inputs,
                        snapshot_ids=res.snapshot_ids,
                        problem=res.problem,
                        submission_problem=res.submission_problem,
                    )
                )
            return RunStockTrace(
                run_id=payload.run.run_id,
                workflow_id=summary.workflow_id,
                revision_id=summary.revision_id,
                entry_id=payload.run.entry_id,
                entry_name=summary.entry_name,
                run_status=payload.run.status,
                started_at=payload.run.started_at,
                ended_at=payload.run.ended_at,
                query=normalized,
                detail_state="pruned",
                details_pruned=True,
                details_pruned_at=None,
                node_counts=tuple(node_counts),
                formula_snapshots=round_snaps,
                matches=(),
            )

        port_map = self._store.load_all_round_port_members(report_id, run_id)
        orders_by_plan = {rec.plan_id: rec.order for rec in order_records}
        fills_by_order: dict[str, list[BookedFill]] = defaultdict(list)
        for bf in booked_fills:
            fills_by_order[bf.order_id].append(bf)

        synthetic_trace = RecordedRoundTrace(
            summary=summary_to_replay_round(summary),
            run=payload.run,
            workflow_id=summary.workflow_id,
            revision_id=summary.revision_id,
            graph=wf_snap.graph,
            formula_snapshots=round_snaps,
            node_results=payload.node_results,
            port_deliveries={
                key: PortDelivery(key[1], delivered=pair[0], skipped=pair[1]) for key, pair in port_map.items()
            },
            plans=payload.plans,
            skips=(),
            trace_skips=payload.skips,
            order_ids=payload.order_ids,
            cancels=payload.cancels,
            watchlist_diffs=payload.watchlist_diffs,
        )
        return trace_run_stock_from_round(
            synthetic_trace,
            query,
            find_order_for_plan=orders_by_plan.get,
            fills_for_order=lambda order_id: fills_by_order.get(order_id, ()),
            skip_targets=tuple(zip(payload.skip_targets, payload.skips, strict=False)),
            entry_name_override=summary.entry_name,
        )

    def member_trace(self, report_id: str, run_id: str, subject: Subject) -> MemberTrace:
        """
        反查回测报告单轮锁定画布上单个证券或持仓主体的逐节点求值轨迹。
        """
        _, wf_snap, round_snaps, summary, payload, _, _ = self._require_round_bundle(report_id, run_id)
        if summary.trace_detail_state != "available":
            return MemberTrace(
                run_id=run_id,
                revision_id=summary.revision_id,
                subject=subject,
                node_ids=(),
                edge_ids=(),
                hops=(),
            )
        port_map = self._store.load_all_round_port_members(report_id, run_id)
        synthetic_trace = RecordedRoundTrace(
            summary=summary_to_replay_round(summary),
            run=payload.run,
            workflow_id=summary.workflow_id,
            revision_id=summary.revision_id,
            graph=wf_snap.graph,
            formula_snapshots=round_snaps,
            node_results=payload.node_results,
            port_deliveries={
                key: PortDelivery(key[1], delivered=pair[0], skipped=pair[1]) for key, pair in port_map.items()
            },
            plans=payload.plans,
            skips=(),
            trace_skips=payload.skips,
            order_ids=payload.order_ids,
            cancels=payload.cancels,
            watchlist_diffs=payload.watchlist_diffs,
        )
        return member_trace_from_round(synthetic_trace, run_id, subject)


def summary_to_replay_round(summary: BacktestRoundSummary) -> ReplayRoundSummary:
    """
    将正式回测报告的单轮摘要转换为画布回放兼容的轮次摘要视图。
    """
    return ReplayRoundSummary(
        run_id=summary.run_id,
        sequence=summary.sequence,
        workflow_id=summary.workflow_id,
        revision_id=summary.revision_id,
        trading_date=summary.trading_date,
        virtual_time=summary.virtual_time,
        entry_id=summary.entry_id,
        entry_name=summary.entry_name,
        trigger_kind=summary.trigger_kind,
        status=summary.status,
        plan_count=summary.plan_count,
        submitted_order_count=summary.submitted_order_count,
        skip_count=summary.skip_count,
        cancel_request_count=summary.cancel_request_count,
        watchlist_change_count=summary.watchlist_change_count,
        has_trade_action=summary.has_trade_action,
        problem=summary.problem,
    )


__all__ = [
    "BacktestService",
    "summary_to_replay_round",
]
