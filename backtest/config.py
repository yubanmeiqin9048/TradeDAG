"""
回测配置锁定、静态图与单元/股票池前置校验及回测撮合协议契约。
"""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from decimal import Decimal
from typing import TYPE_CHECKING, Literal, Protocol

from contracts.backtest import (
    BacktestApproximations,
    BacktestMatchingConfig,
    BacktestUnitConfig,
    BacktestUnitOverride,
)
from contracts.common import BEIJING, Clock, Problem, Rejected
from contracts.execution import Order
from contracts.formulas import Dependencies, Formulas, FormulaSnapshot
from contracts.ledger import FeeRule
from contracts.runtime import UnitOfWork
from contracts.watchlists import WatchlistLifetime
from contracts.workflows import (
    CancelNode,
    Graph,
    Node,
    SortNode,
    SourceNode,
    TradeNode,
    TriggerNode,
)
from market.calendar import XshgCalendar
from market.point_in_time import PointInTimeSourceBackend
from portfolio.ledger import DEFAULT_SIMULATION_FEE, WorkbenchLedger
from scheduler.graph import Step, analyze, entry_scopes, unit_ids, uses, watchlist_ids
from scheduler.store import dump, identity
from scheduler.watchlists import WatchlistService

from .clock import (
    CLOSE_AUCTION_TIME,
    OPEN_AUCTION_TIME,
    CompiledSchedulePlan,
    compile_workflow_schedules,
    resolve_open_trading_days,
)

if TYPE_CHECKING:
    from .sandbox import BacktestSandbox

_CENT = Decimal("0.01")
_NAV_QUANT = Decimal("0.000001")
_PCT_QUANT = Decimal("0.0001")
_DEFAULT_LIVE_UNIT_INITIAL_CAPITAL = Decimal("100000.00")
_DEFAULT_VIRTUAL_UNIT_INITIAL_CAPITAL = Decimal("1000000.00")
_DEFAULT_MAX_CHAIN_DEPTH = 12


class BacktestStoppedError(Exception):
    """
    回测任务收到用户协作取消或宿主退出信号时抛出的内部停止异常。
    """


@dataclass(frozen=True)
class LockedWorkflowSpec:
    """
    回测启动瞬间深拷贝锁定的单张工作流修订或草稿图规格。
    """

    workflow_id: str
    revision_id: str
    graph: Graph
    workflow_name: str = ""
    source_kind: Literal["revision", "draft"] = "revision"


@dataclass(frozen=True)
class WatchlistMeta:
    """
    回测启动瞬间捕获的股票池基础定义（不含正式池现有成员，回测沙箱从空池起步）。
    """

    watchlist_id: str
    name: str
    lifetime: WatchlistLifetime


class BacktestTickMatcher(Protocol):
    """
    在每个市场检查点对 `effective_at < virtual_now` 的在途委托执行回测撮合的可插拔策略协议。
    """

    def on_open_auction(self, sandbox: BacktestSandbox, at: datetime) -> None:
        """
        在 `09:25:00` 开盘集合竞价检查点撮合符合条件的在途委托。
        """
        ...

    def on_continuous_tick(self, sandbox: BacktestSandbox, at: datetime) -> None:
        """
        在连续竞价整分钟检查点撮合 `effective_at < at` 的在途委托。
        """
        ...

    def on_close_auction(self, sandbox: BacktestSandbox, at: datetime) -> None:
        """
        在 `15:00:00` 收盘集合竞价检查点撮合符合条件的在途委托。
        """
        ...


@dataclass(frozen=True)
class PreparedBacktestConfig:
    """
    启动前单事务校验并深拷贝锁定的回测执行配置。
    """

    workflows: tuple[LockedWorkflowSpec, ...]
    workflow_steps: dict[str, tuple[Step, ...]]
    entry_steps: dict[tuple[str, str], tuple[TriggerNode, tuple[Step, ...]]]
    formula_snapshots: dict[str, FormulaSnapshot]
    units: tuple[BacktestUnitConfig, ...]
    watchlists: tuple[WatchlistMeta, ...]
    trading_days: tuple[date, ...]
    schedule_plan: CompiledSchedulePlan
    matching: BacktestMatchingConfig
    approximations: BacktestApproximations
    virtual_ceiling: datetime | None = None


def _node_display_name(node: Node) -> str:
    if node.name.strip():
        return node.name.strip()
    if isinstance(node.config, TriggerNode) and node.config.name.strip():
        return node.config.name.strip()
    return node.node_id


def _is_no_cancel_window(at: datetime) -> bool:
    t = at.astimezone(BEIJING).time()
    return time(9, 20) <= t < OPEN_AUCTION_TIME or time(14, 57) <= t < CLOSE_AUCTION_TIME


def _order_status_label(order: Order) -> str:
    if order.termination == "filled":
        return "全部成交"
    if order.termination == "remainder_cancelled":
        return "已撤余量" if order.filled_shares > 0 else "已撤单"
    if order.termination in ("rejected", "not_sent"):
        return "已拒绝"
    if order.cancel_state == "requested":
        return "待撤单"
    if order.filled_shares > 0:
        return "部分成交"
    return "在途挂单"


def prepare_backtest_config(
    *,
    uow: UnitOfWork,
    workflows: Sequence[LockedWorkflowSpec],
    formulas: Formulas,
    ledger: WorkbenchLedger,
    watchlists: WatchlistService | None,
    sources: PointInTimeSourceBackend,
    calendar: XshgCalendar,
    real_clock: Clock,
    start_date: date,
    end_date: date,
    unit_overrides: Mapping[str, BacktestUnitOverride] | None = None,
    manual_schedules: Mapping[tuple[str, str], Sequence[str]] | None = None,
    matching: BacktestMatchingConfig | None = None,
    approximations: BacktestApproximations | None = None,
) -> PreparedBacktestConfig:
    """
    在回测启动前执行完整静态图校验、公式快照锁定、回测单元映射与触发时刻对齐；
    全部在单个只读短事务内完成，后续回测执行零主库访问。
    """
    if not workflows:
        raise Rejected(Problem("invalid", "至少需要选择一张交易工作流", field="workflows"))

    resolved_matching = matching if matching is not None else BacktestMatchingConfig()
    if not resolved_matching.slippage_value.is_finite() or resolved_matching.slippage_value < 0:
        raise Rejected(Problem("invalid", "滑点数值须为非负有限数", field="slippage_value"))
    cap = resolved_matching.volume_participation_cap
    if cap is not None and (not cap.is_finite() or cap <= 0 or cap > Decimal(1)):
        raise Rejected(Problem("invalid", "成交量参与比例上限须在 (0, 1] 范围内", field="volume_participation_cap"))

    resolved_approx = approximations if approximations is not None else BacktestApproximations()
    live_now_bj = real_clock.now().astimezone(BEIJING)
    live_today = live_now_bj.date()
    open_days = resolve_open_trading_days(
        calendar,
        start_date,
        end_date,
        live_today=live_today,
        live_now=live_now_bj,
    )
    virtual_ceiling = live_now_bj if open_days[-1] == live_today and live_now_bj.time() < CLOSE_AUCTION_TIME else None

    locked_workflows = tuple(
        LockedWorkflowSpec(
            spec.workflow_id,
            spec.revision_id,
            copy.deepcopy(spec.graph),
            workflow_name=spec.workflow_name or spec.workflow_id,
            source_kind=spec.source_kind,
        )
        for spec in workflows
    )
    schedule_plan = compile_workflow_schedules(
        tuple((spec.workflow_id, spec.graph) for spec in locked_workflows),
        manual_schedules=manual_schedules,
    )

    catalog = {(s.plugin_id, s.strategy_id) for s in sources.strategies()}
    for spec in locked_workflows:
        for node in spec.graph.nodes:
            if isinstance(node.config, SourceNode) and (node.config.plugin_id, node.config.strategy_id) not in catalog:
                raise Rejected(
                    Problem(
                        "invalid",
                        "来源策略不在目录中",
                        workflow_id=spec.workflow_id,
                        node_id=node.node_id,
                        field="strategy_id",
                    )
                )

    overrides_map = dict(unit_overrides) if unit_overrides is not None else {}
    for uid, ov in overrides_map.items():
        if ov.initial_capital is not None and (
            not ov.initial_capital.is_finite() or ov.initial_capital <= Decimal(0) or ov.initial_capital % _CENT != 0
        ):
            raise Rejected(
                Problem(
                    "invalid",
                    f"回测单元 {uid} 初始资金须大于 0 且精确到分",
                    field="unit_overrides",
                )
            )

    referenced_uids: list[str] = []
    referenced_wls: list[str] = []
    workflow_steps_map: dict[str, tuple[Step, ...]] = {}
    entry_steps_map: dict[tuple[str, str], tuple[TriggerNode, tuple[Step, ...]]] = {}
    locked_snapshots: dict[str, FormulaSnapshot] = {}
    preview_snap_fn = getattr(formulas, "preview_snapshot", None)

    with uow.read() as tx:
        for spec in locked_workflows:
            wid = spec.workflow_id
            g = spec.graph
            try:
                steps = analyze(g)
            except Rejected as exc:
                raise Rejected(replace(exc.problem, workflow_id=wid)) from exc

            constant_uses: set[str] = set()
            constant_outputs: dict[str, frozenset[str]] = {}
            signal_outputs: dict[str, set[str]] = {}
            wf_uids: list[str] = []
            has_trade_or_cancel = False

            for step in steps:
                n = step.node
                if n.enabled and isinstance(n.config, (TradeNode, CancelNode)):
                    has_trade_or_cancel = True
                ids = tuple(u for u in unit_ids(n.config) if u.strip())
                if ids:
                    found_units = {u.unit_id for u in ledger.units(tx, ids) if not u.archived}
                    if found_units != set(ids):
                        raise Rejected(
                            Problem("invalid", "交易单元不存在或已归档", wid, node_id=n.node_id, field="unit_ids")
                        )
                    for uid in ids:
                        if uid not in wf_uids:
                            wf_uids.append(uid)
                        if uid not in referenced_uids:
                            referenced_uids.append(uid)

                for wl_id in watchlist_ids(n.config):
                    if watchlists is None or not watchlists.exists(tx, wl_id):
                        raise Rejected(
                            Problem("invalid", "目标股票池不存在", wid, node_id=n.node_id, field="watchlist_id")
                        )
                    if wl_id not in referenced_wls:
                        referenced_wls.append(wl_id)

                for u in uses(n.config):
                    try:
                        deps = formulas.validate_use(tx, u, step.context)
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
                        if key not in locked_snapshots and callable(preview_snap_fn):
                            locked_snapshots[key] = preview_snap_fn(tx, f"btlock-{identity()}", u)

            if has_trade_or_cancel and not wf_uids:
                raise Rejected(
                    Problem("invalid", "工作流中的交易或撤单节点缺少明确的交易单元归属", wid, field="unit_ids")
                )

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

            workflow_steps_map[wid] = steps
            scopes = entry_scopes(g, steps)
            for eid, scope_pair in scopes.items():
                entry_steps_map[(wid, eid)] = scope_pair

        unknown_overrides = set(overrides_map) - set(referenced_uids)
        if unknown_overrides:
            bad_uid = min(unknown_overrides)
            raise Rejected(Problem("invalid", f"覆写的交易单元 {bad_uid} 未被所选工作流引用", field="unit_overrides"))

        formal_units = {u.unit_id: u for u in ledger.units(tx, tuple(referenced_uids))} if referenced_uids else {}
        try:
            account_fee: FeeRule | None = ledger.fee_rule(tx)
        except Rejected:
            account_fee = None

        unit_configs: list[BacktestUnitConfig] = []
        for uid in referenced_uids:
            u = formal_units[uid]
            if u.environment == "simulated":
                cycles = ledger.cycles(tx, uid)
                active_cycle = next((c for c in cycles if c.cycle_id == u.cycle_id), cycles[-1] if cycles else None)
                default_cap = (
                    active_cycle.initial_cash
                    if active_cycle is not None and active_cycle.initial_cash > 0
                    else _DEFAULT_VIRTUAL_UNIT_INITIAL_CAPITAL
                )
                default_fee = u.fee_rule if u.fee_rule is not None else (account_fee or DEFAULT_SIMULATION_FEE)
            else:
                default_cap = _DEFAULT_LIVE_UNIT_INITIAL_CAPITAL
                default_fee = account_fee if account_fee is not None else DEFAULT_SIMULATION_FEE

            ov = overrides_map.get(uid)
            final_cap = (
                ov.initial_capital.quantize(_CENT)
                if ov is not None and ov.initial_capital is not None
                else default_cap.quantize(_CENT)
            )
            final_fee = ov.fee_rule if ov is not None and ov.fee_rule is not None else default_fee
            unit_configs.append(
                BacktestUnitConfig(
                    unit_id=uid,
                    name=u.config.name,
                    source_environment=u.environment,
                    max_holdings=u.config.max_holdings,
                    max_single_position_pct=u.config.max_single_position_pct,
                    initial_capital=final_cap,
                    fee_rule=final_fee,
                )
            )

    watchlist_metas: list[WatchlistMeta] = []
    if watchlists is not None:
        for wl_id in referenced_wls:
            wl_summary, _, _ = watchlists.read_scope_snapshot(wl_id)
            watchlist_metas.append(
                WatchlistMeta(
                    watchlist_id=wl_summary.watchlist_id,
                    name=wl_summary.name,
                    lifetime=wl_summary.lifetime,
                )
            )

    return PreparedBacktestConfig(
        workflows=locked_workflows,
        workflow_steps=workflow_steps_map,
        entry_steps=entry_steps_map,
        formula_snapshots=locked_snapshots,
        units=tuple(unit_configs),
        watchlists=tuple(watchlist_metas),
        trading_days=open_days,
        schedule_plan=schedule_plan,
        matching=resolved_matching,
        approximations=resolved_approx,
        virtual_ceiling=virtual_ceiling,
    )
