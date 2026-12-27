"""
历史回测与画布回放独立执行域：隔离沙箱会话、1 分钟离散虚拟事件时钟与回放管理。
"""

from .clock import (
    CLOSE_AUCTION_TIME,
    OPEN_AUCTION_TIME,
    PRE_OPEN_SETTLEMENT_TIME,
    CompiledSchedulePlan,
    ScheduledTriggerDispatch,
    VirtualClock,
    align_trigger_checkpoint_time,
    compile_workflow_schedules,
    next_intraday_checkpoint,
    resolve_open_trading_days,
)
from .corporate_and_valuation import (
    BacktestValuationTracker,
    consume_sellable_lots_fifo,
    resolve_buy_fill_same_day_sellable,
    settle_pre_open_corporate_actions,
)
from .matching_fine import FineBacktestMatcher
from .matching_standard import StandardBacktestMatcher, build_backtest_matcher
from .metrics import (
    DEFAULT_BENCHMARK_SECURITY,
    build_comparison_response,
    compute_scope_performance,
    load_benchmark_nav_series,
    parse_benchmark_security,
)
from .replay import CanvasReplayManager, CanvasReplaySession, SourcesBackendAdapter
from .sandbox import (
    BacktestSandbox,
    BacktestStoppedError,
    BacktestTickMatcher,
    LockedWorkflowSpec,
    PreparedBacktestConfig,
    RecordedRoundTrace,
    WatchlistMeta,
    prepare_backtest_config,
)
from .service import BacktestService

__all__ = [
    "CLOSE_AUCTION_TIME",
    "DEFAULT_BENCHMARK_SECURITY",
    "OPEN_AUCTION_TIME",
    "PRE_OPEN_SETTLEMENT_TIME",
    "BacktestSandbox",
    "BacktestService",
    "BacktestStoppedError",
    "BacktestTickMatcher",
    "BacktestValuationTracker",
    "CanvasReplayManager",
    "CanvasReplaySession",
    "CompiledSchedulePlan",
    "FineBacktestMatcher",
    "LockedWorkflowSpec",
    "PreparedBacktestConfig",
    "RecordedRoundTrace",
    "ScheduledTriggerDispatch",
    "SourcesBackendAdapter",
    "StandardBacktestMatcher",
    "VirtualClock",
    "WatchlistMeta",
    "align_trigger_checkpoint_time",
    "build_backtest_matcher",
    "build_comparison_response",
    "compile_workflow_schedules",
    "compute_scope_performance",
    "consume_sellable_lots_fifo",
    "load_benchmark_nav_series",
    "next_intraday_checkpoint",
    "parse_benchmark_security",
    "prepare_backtest_config",
    "resolve_buy_fill_same_day_sellable",
    "resolve_open_trading_days",
    "settle_pre_open_corporate_actions",
]
