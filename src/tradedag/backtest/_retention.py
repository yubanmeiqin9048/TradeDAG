from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from itertools import pairwise

from tradedag.backtest._diagnostics import issue_node_count, skip_reason, top_skip_reasons
from tradedag.backtest._sql import StagedRounds, StoredRoundPayload
from tradedag.backtest.models import (
    BacktestDailySnapshot,
    BacktestDecision,
    BacktestEntryActivity,
    BacktestRoundSummary,
)
from tradedag.backtest.runner import LockedWorkflowSpec, RecordedRoundTrace
from tradedag.trading.planning.planner import POSITION_LIMIT_SKIP_REASONS


@dataclass
class _EntryCounts:
    name: str
    runs: int = 0
    timeouts: int = 0
    plans: int = 0
    skip_runs: int = 0
    submitted: int = 0
    detail_runs: int = 0
    skip_reasons: Counter[str] = field(default_factory=Counter)


class ReportRounds(AbstractContextManager["ReportRounds"]):
    def __init__(self, workflows: Sequence[LockedWorkflowSpec]) -> None:
        self._names = {w.workflow_id: w.workflow_name or w.workflow_id for w in workflows}
        self._entries: dict[tuple[str, str], _EntryCounts] = {}
        self.rows = StagedRounds()

    def __exit__(self, *exc_info: object) -> None:
        self.rows.close()

    @property
    def count(self) -> int:
        return self.rows.count

    def append(self, trace: RecordedRoundTrace) -> None:
        s = trace.summary
        summary = BacktestRoundSummary(
            run_id=s.run_id,
            sequence=s.sequence,
            workflow_id=s.workflow_id,
            workflow_name=self._names[s.workflow_id],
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
            trace_detail_state=trace.trace_detail_state,
            problem=s.problem,
            issue_node_count=issue_node_count(trace.node_results),
        )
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
        self.rows.add_round(
            summary,
            payload,
            (
                (node_id, port_id, delivery.delivered, delivery.skipped)
                for (node_id, port_id), delivery in trace.port_deliveries.items()
            ),
        )
        key = (s.workflow_id, s.entry_id)
        if key not in self._entries:
            self._entries[key] = _EntryCounts(s.entry_name)
        counts = self._entries[key]
        counts.runs += 1
        counts.timeouts += s.status == "timed_out"
        counts.plans += s.plan_count
        counts.submitted += s.submitted_order_count
        counts.skip_runs += s.skip_count > 0
        counts.detail_runs += summary.trace_detail_state == "available"
        for decision in _round_decisions(summary, payload):
            self.rows.add_decision(decision)
            if decision.kind in ("skip", "blocked"):
                counts.skip_reasons[decision.reason] += 1

    def add_limit_resets(self, daily: Mapping[str, Sequence[BacktestDailySnapshot]]) -> None:
        for uid, snapshots in daily.items():
            for previous, current in pairwise(snapshots):
                closing = previous.exposure
                if closing.position_limit != closing.base_position_limit:
                    self.rows.add_limit_reset(uid, previous, current.trading_date)

    def entry_activity(self) -> tuple[BacktestEntryActivity, ...]:
        return tuple(
            BacktestEntryActivity(
                workflow_id=workflow_id,
                workflow_name=self._names[workflow_id],
                entry_id=entry_id,
                entry_name=counts.name,
                runs=counts.runs,
                timeouts=counts.timeouts,
                plans=counts.plans,
                skips=counts.skip_reasons.total(),
                skip_reasons=top_skip_reasons(counts.skip_reasons),
                skip_runs=counts.skip_runs,
                submitted=counts.submitted,
                detail_runs=counts.detail_runs,
            )
            for (workflow_id, entry_id), counts in self._entries.items()
        )


def _round_decisions(source: BacktestRoundSummary, payload: StoredRoundPayload) -> Iterator[BacktestDecision]:
    for result in payload.node_results:
        for action in result.position_limit_actions:
            if action.outcome != "applied":
                continue
            yield BacktestDecision(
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
