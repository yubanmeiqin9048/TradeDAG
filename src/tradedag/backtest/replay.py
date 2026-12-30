"""
画布回放有界 TTL 内存会话池管理：持有不可变 BacktestRunArtifact，支持草稿/修订回放、逐轮追溯及零重算转存正式报告。
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from threading import Event, Lock
from typing import Literal
from uuid import uuid4

from tradedag_sdk.types import Clock, Problem, Rejected, Subject

from tradedag.advice import AdviceRouter, AdviceService
from tradedag.backtest.models import (
    BacktestApproximations,
    BacktestMatchingConfig,
    BacktestUnitOverride,
    CanvasReplayCancelResult,
    CanvasReplayDeleteResult,
    CanvasReplayRunDetail,
    CanvasReplaySessionSummary,
)
from tradedag.backtest.runner import (
    CENT,
    BacktestRunArtifact,
    BacktestRunner,
    BacktestStoppedError,
    LockedWorkflowSpec,
    SourcesBackendAdapter,
    prepare_backtest_config,
)
from tradedag.formula.models import Formulas
from tradedag.kernel.calendar import XshgCalendar
from tradedag.kernel.types import Page, SortOrder
from tradedag.market.historical_cache import HistoricalMarketCache
from tradedag.market.point_in_time import PointInTimeSourceBackend
from tradedag.sources.models import Sources
from tradedag.trading.ledger.service import WorkbenchLedger
from tradedag.trading.venues.sim_historical import HistoricalTickMatcher
from tradedag.watchlist.service import WatchlistService
from tradedag.workflow.environments.live import pin_providers
from tradedag.workflow.models import Graph, Member, MemberTrace, PortResult, RunStockTrace
from tradedag.workflow.service import WorkflowService

_PCT_QUANT = Decimal("0.0001")
_DEFAULT_MAX_REPLAY_SESSIONS = 32
_DEFAULT_REPLAY_TTL_SECONDS = 3600.0


@dataclass(frozen=True)
class CanvasReplaySession:
    """
    内存池中保存的单次画布回放不可变会话，持有完整产出物供逐轮追溯与零重算转存正式报告复用。
    """

    workflow_id: str
    session_id: str
    summary: CanvasReplaySessionSummary
    artifact: BacktestRunArtifact
    created_at: datetime
    manual_schedules: dict[str, tuple[str, ...]] = field(default_factory=dict)


class CanvasReplayManager:
    """
    按 `(workflow_id, session_id)` 隔离的有界 TTL 内存画布回放会话池管理器。
    默认最多保留最近 32 个未过期会话，同会话标识重跑原地覆盖，支持协作取消与手动清除。
    """

    def __init__(
        self,
        *,
        workflows: WorkflowService,
        watchlists: WatchlistService | None,
        formulas: Formulas,
        ledger: WorkbenchLedger,
        sources: Sources,
        market_history_cache: HistoricalMarketCache | None,
        clock: Clock,
        calendar: XshgCalendar | None = None,
        advice: AdviceService | AdviceRouter | None = None,
        max_sessions: int = _DEFAULT_MAX_REPLAY_SESSIONS,
        ttl_seconds: float | None = _DEFAULT_REPLAY_TTL_SECONDS,
        matcher_factory: Callable[[BacktestMatchingConfig], HistoricalTickMatcher | None] | None = None,
        pre_open_hook: Callable[[BacktestRunner, date], None] | None = None,
    ) -> None:
        self._workflows = workflows
        self._watchlists = watchlists
        self._formulas = formulas
        self._ledger = ledger
        self._sources = sources
        self._advice = advice
        self._market_cache = market_history_cache
        self._clock = clock
        self._calendar = calendar if calendar is not None else XshgCalendar()
        self._max_sessions = max(1, max_sessions)
        self._ttl_seconds = ttl_seconds
        self._matcher_factory = matcher_factory
        self._pre_open_hook = pre_open_hook
        self._lock = Lock()
        self._sessions: OrderedDict[tuple[str, str], CanvasReplaySession] = OrderedDict()
        self._inflight: dict[tuple[str, str], list[Event]] = {}
        self._cancelled_before_start: OrderedDict[tuple[str, str], None] = OrderedDict()

    def _require_market_cache(self) -> HistoricalMarketCache:
        if self._market_cache is None:
            raise Rejected(Problem("unsupported", "当前工作台实例未挂载本地历史行情缓存服务"))
        return self._market_cache

    def _prune_expired_locked(self, now: datetime) -> None:
        if self._ttl_seconds is None:
            return
        expired = [
            key
            for key, session in self._sessions.items()
            if (now - session.created_at).total_seconds() > self._ttl_seconds
        ]
        for key in expired:
            self._sessions.pop(key, None)

    def _resolve_graph(
        self,
        workflow_id: str,
        *,
        source_kind: Literal["draft", "revision"],
        graph: Graph | None,
        revision_id: str | None,
    ) -> tuple[str, Literal["draft", "revision"], str, Graph]:
        wf = self._workflows.get_workflow(workflow_id)
        if graph is not None:
            return wf.name, source_kind, (revision_id or wf.revision_id), graph
        if revision_id is not None:
            rev = self._workflows.get_revision(workflow_id, revision_id)
            return wf.name, "revision", rev.revision_id, rev.graph
        if source_kind == "draft":
            draft_state = self._workflows.get_draft(workflow_id)
            if draft_state.draft is not None:
                return wf.name, "draft", draft_state.draft.base_revision_id, draft_state.draft.graph
        rev = self._workflows.get_revision(workflow_id, wf.revision_id)
        return wf.name, "revision", rev.revision_id, rev.graph

    @staticmethod
    def _normalize_manual_schedules(
        workflow_id: str,
        manual_schedules: Mapping[str, Sequence[str]] | None,
    ) -> dict[tuple[str, str], tuple[str, ...]]:
        if not manual_schedules:
            return {}
        normalized: dict[tuple[str, str], tuple[str, ...]] = {}
        prefix = f"{workflow_id}:"
        for raw_key, times in manual_schedules.items():
            entry_id = raw_key.removeprefix(prefix)
            normalized[(workflow_id, entry_id)] = tuple(times)
        return normalized

    def run_replay(
        self,
        workflow_id: str,
        *,
        start_date: date,
        end_date: date,
        source_kind: Literal["draft", "revision"] = "draft",
        graph: Graph | None = None,
        revision_id: str | None = None,
        session_id: str | None = None,
        unit_overrides: Mapping[str, BacktestUnitOverride] | None = None,
        manual_schedules: Mapping[str, Sequence[str]] | None = None,
        matching: BacktestMatchingConfig | None = None,
        approximations: BacktestApproximations | None = None,
    ) -> CanvasReplaySessionSummary:
        """
        针对指定工作流草稿或修订执行区间画布回放，生成不可变产出物会话并存入有界 TTL 内存池。
        """
        market_cache = self._require_market_cache()
        wf_name, resolved_kind, resolved_rev_id, resolved_graph = self._resolve_graph(
            workflow_id,
            source_kind=source_kind,
            graph=graph,
            revision_id=revision_id,
        )
        normalized_manual = self._normalize_manual_schedules(workflow_id, manual_schedules)
        resolved_matching = matching if matching is not None else BacktestMatchingConfig()
        resolved_session_id = session_id.strip() if session_id and session_id.strip() else f"replay-{uuid4().hex}"
        key = (workflow_id, resolved_session_id)
        cancel_event = Event()
        with self._lock:
            self._prune_expired_locked(self._clock.now())
            if key in self._cancelled_before_start:
                self._cancelled_before_start.pop(key, None)
                cancel_event.set()
            if sum(map(len, self._inflight.values())) >= self._max_sessions:
                raise Rejected(Problem("blocked", "画布回放并发数已达上限，请稍后重试", workflow_id=workflow_id))
            for previous in self._inflight.get(key, ()):
                previous.set()
            self._inflight.setdefault(key, []).append(cancel_event)

        release_pins = None
        try:
            pinned_sources, pinned_market, pinned_advice, release_pins = pin_providers(
                self._sources, market_cache.market, self._advice
            )
            if cancel_event.is_set():
                raise Rejected(Problem("blocked", "画布回放已由用户取消", workflow_id=workflow_id))
            sources_backend: PointInTimeSourceBackend = SourcesBackendAdapter(pinned_sources)
            prepared = prepare_backtest_config(
                uow=self._workflows.uow,
                workflows=(
                    LockedWorkflowSpec(
                        workflow_id,
                        resolved_rev_id,
                        resolved_graph,
                        workflow_name=wf_name,
                        source_kind=resolved_kind,
                    ),
                ),
                formulas=self._formulas,
                ledger=self._ledger,
                watchlists=self._watchlists,
                sources=sources_backend,
                calendar=self._calendar,
                real_clock=self._clock,
                start_date=start_date,
                end_date=end_date,
                unit_overrides=unit_overrides,
                manual_schedules=normalized_manual,
                matching=resolved_matching,
                approximations=approximations,
            )
            matcher = self._matcher_factory(prepared.matching) if self._matcher_factory is not None else None
            runner = BacktestRunner(
                prepared,
                market_cache=market_cache.bound_to(pinned_market),
                sources_backend=sources_backend,
                formulas=self._formulas,
                calendar=self._calendar,
                matcher=matcher,
                pre_open_hook=self._pre_open_hook,
                should_stop=cancel_event.is_set,
                advice=pinned_advice,
            )
            try:
                artifact = runner.run()
            except BacktestStoppedError as exc:
                raise Rejected(Problem("blocked", "画布回放已由用户取消", workflow_id=workflow_id)) from exc
            if cancel_event.is_set():
                raise Rejected(Problem("blocked", "画布回放已由用户取消", workflow_id=workflow_id))

            created_at = self._clock.now()
            total_init = sum((cfg.initial_capital for cfg in prepared.units), Decimal(0)).quantize(CENT)
            portfolio_daily = artifact.portfolio_daily_snapshots
            if portfolio_daily:
                ending_eq = portfolio_daily[-1].total_equity
                ending_nav = portfolio_daily[-1].nav
            else:
                ending_eq = total_init
                ending_nav = Decimal("1.000000")
            total_ret_pct = (
                ((ending_eq / total_init - Decimal(1)) * Decimal(100)).quantize(_PCT_QUANT, rounding=ROUND_HALF_UP)
                if total_init > 0
                else Decimal(0)
            )
            summary = CanvasReplaySessionSummary(
                session_id=resolved_session_id,
                workflow_id=workflow_id,
                source_kind=resolved_kind,
                revision_id=resolved_rev_id,
                start_date=start_date,
                end_date=end_date,
                trading_days=prepared.trading_days,
                created_at=created_at,
                initial_capital=total_init,
                ending_equity=ending_eq,
                starting_nav=Decimal("1.000000"),
                ending_nav=ending_nav,
                total_return_pct=total_ret_pct,
                total_rounds=len(artifact.rounds),
                trade_action_rounds=sum(1 for r in artifact.rounds if r.summary.has_trade_action),
                order_count=len(artifact.orders),
                fill_count=len(artifact.fills),
                cancelled_order_count=sum(1 for o in artifact.orders if o.termination == "remainder_cancelled"),
                matching=prepared.matching,
                assumptions=artifact.assumptions,
                units=artifact.unit_summaries,
                portfolio_daily_snapshots=portfolio_daily,
                days=artifact.days,
                orders=artifact.orders,
                plans=artifact.plans,
                fills=artifact.fills,
                cancels=artifact.cancels,
                dividends=artifact.dividends,
            )
            session = CanvasReplaySession(
                workflow_id=workflow_id,
                session_id=resolved_session_id,
                summary=summary,
                artifact=artifact,
                created_at=created_at,
                manual_schedules={f"{wid}:{eid}": times for (wid, eid), times in normalized_manual.items()},
            )
            with self._lock:
                if cancel_event.is_set():
                    raise Rejected(Problem("blocked", "画布回放已由用户取消", workflow_id=workflow_id))
                self._prune_expired_locked(created_at)
                self._sessions.pop(key, None)
                self._sessions[key] = session
                while len(self._sessions) > self._max_sessions:
                    self._sessions.popitem(last=False)
            return summary
        finally:
            with self._lock:
                events = self._inflight.get(key)
                if events is not None:
                    if cancel_event in events:
                        events.remove(cancel_event)
                    if not events:
                        self._inflight.pop(key, None)
                self._cancelled_before_start.pop(key, None)
            if release_pins is not None:
                release_pins()

    def cancel_replay(
        self,
        workflow_id: str,
        *,
        session_id: str | None = None,
    ) -> CanvasReplayCancelResult:
        """
        向指定工作流正在执行的在途画布回放发送协作取消信号，不污染已有已完成回放会话。
        """
        self._workflows.get_workflow(workflow_id)
        target_sid = session_id.strip() if session_id and session_id.strip() else None
        matched = False
        with self._lock:
            for (wid, sid), events in self._inflight.items():
                if wid == workflow_id and (target_sid is None or sid == target_sid):
                    for ev in events:
                        ev.set()
                        matched = True
            if not matched and target_sid is not None:
                key = (workflow_id, target_sid)
                self._cancelled_before_start[key] = None
                self._cancelled_before_start.move_to_end(key)
                while len(self._cancelled_before_start) > self._max_sessions:
                    self._cancelled_before_start.popitem(last=False)
        return CanvasReplayCancelResult(
            workflow_id=workflow_id,
            session_id=target_sid,
            cancelled=matched,
        )

    def get_session(self, workflow_id: str, session_id: str) -> CanvasReplaySession:
        """
        读取内存池中指定的画布回放会话并刷新其 LRU 顺序；不存在或已过期时抛出 `not_found`。
        """
        key = (workflow_id, session_id)
        now = self._clock.now()
        with self._lock:
            self._prune_expired_locked(now)
            session = self._sessions.get(key)
            if session is None:
                raise Rejected(
                    Problem("not_found", f"画布回放会话 {session_id} 不存在或已清理", workflow_id=workflow_id)
                )
            self._sessions.move_to_end(key)
            return session

    def get_summary(self, workflow_id: str, session_id: str) -> CanvasReplaySessionSummary:
        """
        查询指定画布回放会话的完整摘要及按交易日组织的轮次时间轴。
        """
        return self.get_session(workflow_id, session_id).summary

    def get_run_detail(self, workflow_id: str, session_id: str, run_id: str) -> CanvasReplayRunDetail:
        """
        查询画布回放单个轮次的冻结工作流图、轮次公式快照、各节点出口计数及交易动作依据。
        """
        session = self.get_session(workflow_id, session_id)
        try:
            trace = session.artifact.get_round(run_id)
        except Rejected as exc:
            raise Rejected(Problem("not_found", f"未在回放会话中找到轮次 {run_id}", workflow_id=workflow_id)) from exc
        return CanvasReplayRunDetail(
            session_id=session_id,
            workflow_id=workflow_id,
            revision_id=trace.revision_id,
            run=trace.run,
            trigger_kind=trace.summary.trigger_kind,
            graph=trace.graph,
            formula_snapshots=trace.formula_snapshots,
            node_results=trace.node_results,
            plans=trace.plans,
            skips=trace.trace_skips,
            orders=session.artifact.round_orders(trace),
            fills=session.artifact.round_fills(trace),
            cancels=trace.cancels,
            watchlist_diffs=trace.watchlist_diffs,
        )

    def port_result(
        self,
        workflow_id: str,
        session_id: str,
        run_id: str,
        node_id: str,
        port_id: str,
    ) -> PortResult:
        """
        查询画布回放单轮指定节点输出端口的交付统计摘要。
        """
        session = self.get_session(workflow_id, session_id)
        return session.artifact.port_result(run_id, node_id, port_id)

    def port_members(
        self,
        workflow_id: str,
        session_id: str,
        run_id: str,
        node_id: str,
        port_id: str,
        offset: int = 0,
        limit: int = 50,
        *,
        order: SortOrder = "asc",
        skipped: bool = False,
    ) -> Page[Member]:
        """
        分页查询画布回放单轮指定节点输出端口的有效成员或不可计算跳过成员。
        """
        session = self.get_session(workflow_id, session_id)
        return session.artifact.port_members(
            run_id,
            node_id,
            port_id,
            order=order,
            offset=offset,
            limit=limit,
            skipped=skipped,
            fetched_at=self._clock.now(),
        )

    def trace_run_stock(self, workflow_id: str, session_id: str, run_id: str, query: str) -> RunStockTrace:
        """
        在画布回放单轮内按证券代码或简称检索流向路径与各回测单元交易决策明细。
        """
        session = self.get_session(workflow_id, session_id)
        return session.artifact.trace_run_stock(run_id, query)

    def member_trace(self, workflow_id: str, session_id: str, run_id: str, subject: Subject) -> MemberTrace:
        """
        反查画布回放单轮内单只证券或持仓主体的逐节点求值轨迹。
        """
        session = self.get_session(workflow_id, session_id)
        return session.artifact.member_trace(run_id, subject)

    def delete_session(self, workflow_id: str, session_id: str) -> CanvasReplayDeleteResult:
        """
        清除内存池中指定的画布回放临时会话。
        """
        self._workflows.get_workflow(workflow_id)
        key = (workflow_id, session_id)
        with self._lock:
            for event in self._inflight.get(key, ()):
                event.set()
            existed = self._sessions.pop(key, None) is not None
        return CanvasReplayDeleteResult(workflow_id=workflow_id, session_id=session_id, cleared=existed)


__all__ = [
    "CanvasReplayManager",
    "CanvasReplaySession",
]
