from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date

from tradedag_sdk.types import PositionKey, Problem, Security

from tradedag.workflow.graph import Step
from tradedag.workflow.models import ComputeNode, NodeResult, WatchlistWriteNode
from tradedag.workflow.nodes import PortDelivery

from .models import (
    BacktestDataIssues,
    BacktestDiagnosticCount,
    BacktestIssueGroup,
    BacktestIssueImpact,
    BacktestIssueSample,
    ReplayRoundSummary,
)

_GROUP_LIMIT = 20
_SAMPLE_LIMIT = 10
_IMPACT_LIMIT = 6
_FAILURE_STATUSES = {"not_computable", "read_failed", "timed_out", "failed", "expired"}


@dataclass(frozen=True, slots=True)
class _Cause:
    workflow_id: str
    source_node_id: str
    code: str
    field: str | None
    formula_id: str | None
    output: str | None
    function: str | None
    reason: str


type _Root = tuple[_Cause, Security | None]


@dataclass(slots=True)
class _Group:
    root_count: int = 0
    propagation_count: int = 0
    blocked_node_count: int = 0
    replace_failure_count: int = 0
    days: set[date] = field(default_factory=set)
    securities: set[Security] = field(default_factory=set)
    samples: list[BacktestIssueSample] = field(default_factory=list)
    has_replace_failure_sample: bool = False


_ISSUE_STATUSES = _FAILURE_STATUSES | {"blocked", "partial", "interrupted"}


def skip_reason(reason: str) -> str:
    """统一统计和检索规划跳过时的原因文本。"""
    return reason.strip() or "未知跳过原因"


def top_skip_reasons(counts: Counter[str]) -> tuple[BacktestDiagnosticCount, ...]:
    """全报告和入口按跳过意图数降序展示相同上限的原因列表。"""
    return tuple(
        BacktestDiagnosticCount(reason=reason, count=count)
        for reason, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:_GROUP_LIMIT]
    )


def issue_node_count(results: tuple[NodeResult, ...]) -> int:
    """统计执行失败、不可计算、受上游阻断、部分跳过或带问题的节点数。"""
    return sum(1 for r in results if r.status in _ISSUE_STATUSES or r.skipped_total or r.problem is not None)


class DataIssueCollector:
    def __init__(self, steps: Mapping[str, tuple[Step, ...]], names: Mapping[tuple[str, str], str]) -> None:
        self._names = names
        self._steps = {(wid, step.node.node_id): step for wid, items in steps.items() for step in items}
        self._replace_nodes = {
            key
            for key, step in self._steps.items()
            if isinstance(step.node.config, WatchlistWriteNode) and step.node.config.operation == "replace"
        }
        self._groups: defaultdict[_Cause, _Group] = defaultdict(_Group)
        self._blocked_count = 0
        self._replace_failures = 0
        self.node_count = 0

    def collect(
        self,
        summary: ReplayRoundSummary,
        results: tuple[NodeResult, ...],
        deliveries: Mapping[tuple[str, str], PortDelivery],
    ) -> None:
        wid = summary.workflow_id
        impacts: defaultdict[_Root, list[NodeResult]] = defaultdict(list)
        blocking: dict[str, dict[_Root, None]] = {}
        for result in results:
            nid = result.node_id
            step = self._steps.get((wid, nid))
            failed = result.status in _FAILURE_STATUSES
            if failed or result.skipped_total:
                self.node_count += 1
            roots: dict[_Root, None] = {}
            if result.status == "blocked" and step:
                for parent in step.parents:
                    roots.update(blocking.get(parent, {}))
            else:
                compute = step is not None and isinstance(step.node.config, ComputeNode)
                if result.skipped_total or compute:
                    roots = dict.fromkeys(_member_roots(wid, result, deliveries, compute=compute))
            if not roots and (failed or result.skipped_total or result.status == "blocked"):
                problem = result.problem
                subject = problem.subject if problem else None
                security = subject.security if isinstance(subject, PositionKey) else subject
                roots[_root(wid, result, problem, security)] = None
            if failed or result.status == "blocked":
                blocking[nid] = roots
            if result.status == "blocked":
                self._blocked_count += 1
                for cause in {cause for cause, _ in roots}:
                    self._groups[cause].blocked_node_count += 1
            elif result.status == "failed" and (wid, nid) in self._replace_nodes:
                self._replace_failures += 1
                for cause in {cause for cause, _ in roots}:
                    self._groups[cause].replace_failure_count += 1
            for cause, security in roots:
                downstream = impacts[cause, security]
                if nid != cause.source_node_id:
                    downstream.append(result)
                    if result.skipped_total and result.status != "blocked":
                        self._groups[cause].propagation_count += 1

        for (cause, security), affected in impacts.items():
            self._count(summary, cause, security, affected)

    def _count(
        self,
        summary: ReplayRoundSummary,
        cause: _Cause,
        security: Security | None,
        affected: list[NodeResult],
    ) -> None:
        group = self._groups[cause]
        group.root_count += 1
        group.days.add(summary.trading_date)
        if security:
            group.securities.add(security)
        full = len(group.samples) >= _SAMPLE_LIMIT
        if full and (group.has_replace_failure_sample or not group.replace_failure_count):
            return
        failure = any(
            result.status == "failed" and (cause.workflow_id, result.node_id) in self._replace_nodes
            for result in affected
        )
        if full and not failure:
            return
        if full:
            group.samples.pop()
        group.has_replace_failure_sample |= failure
        if len(affected) > _IMPACT_LIMIT:
            affected.sort(key=lambda result: self._impact_priority(cause.workflow_id, result))
        group.samples.append(
            BacktestIssueSample(
                run_id=summary.run_id,
                sequence=summary.sequence,
                trading_date=summary.trading_date,
                security=security,
                affected_node_count=len(affected),
                impacts=tuple(self._impact(cause, result) for result in affected[:_IMPACT_LIMIT]),
            )
        )

    def _impact_priority(self, wid: str, result: NodeResult) -> int:
        if (wid, result.node_id) in self._replace_nodes:
            return 0
        return 1 if result.status in ("failed", "blocked") else 2

    def _impact(self, cause: _Cause, result: NodeResult) -> BacktestIssueImpact:
        if result.status in ("failed", "blocked") and result.problem:
            reason = result.problem.message
        elif result.status == "not_computable":
            reason = "全部成员不可计算"
        else:
            reason = "跳过该证券"
        return BacktestIssueImpact(
            node_id=result.node_id,
            node_name=self._names.get((cause.workflow_id, result.node_id), result.node_id),
            status=result.status,
            reason=reason,
        )

    def snapshot(self) -> BacktestDataIssues:
        ranked = sorted(self._groups.items(), key=lambda pair: -pair[1].root_count)
        return BacktestDataIssues(
            root_count=sum(group.root_count for group in self._groups.values()),
            propagation_count=sum(group.propagation_count for group in self._groups.values()),
            affected_day_count=len({day for group in self._groups.values() for day in group.days}),
            affected_security_count=len({sec for group in self._groups.values() for sec in group.securities}),
            blocked_node_count=self._blocked_count,
            replace_failure_count=self._replace_failures,
            groups=tuple(
                BacktestIssueGroup(
                    workflow_id=cause.workflow_id,
                    source_node_id=cause.source_node_id,
                    source_node_name=self._names.get((cause.workflow_id, cause.source_node_id), cause.source_node_id),
                    code=cause.code,
                    field=cause.field,
                    formula_id=cause.formula_id,
                    output=cause.output,
                    function=cause.function,
                    reason=cause.reason,
                    root_count=group.root_count,
                    propagation_count=group.propagation_count,
                    affected_day_count=len(group.days),
                    affected_security_count=len(group.securities),
                    blocked_node_count=group.blocked_node_count,
                    replace_failure_count=group.replace_failure_count,
                    samples=tuple(group.samples),
                )
                for cause, group in ranked[:_GROUP_LIMIT]
            ),
        )

    def reasons(self) -> tuple[BacktestDiagnosticCount, ...]:
        counts: Counter[str] = Counter()
        for cause, group in self._groups.items():
            counts[cause.reason] += group.root_count
        return tuple(
            BacktestDiagnosticCount(reason=reason, count=count)
            for reason, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:_GROUP_LIMIT]
        )


def _member_roots(
    wid: str,
    result: NodeResult,
    deliveries: Mapping[tuple[str, str], PortDelivery],
    *,
    compute: bool,
) -> Iterator[_Root]:
    nid = result.node_id
    for pid in [port.port_id for port in result.ports] or [""]:
        delivery = deliveries.get((nid, pid))
        if delivery is None:
            continue
        for member in delivery.skipped:
            problem = member.problem or result.problem
            if not problem and member.stop_reason:
                problem = Problem("missing_input", member.stop_reason, node_id=nid)
            yield _root(wid, result, problem, member.security)
        if compute:
            for member in delivery.delivered:
                for value in member.computed_fields:
                    if value.source_node_id == nid and value.problem and value.problem.node_id in (None, nid):
                        yield _root(wid, result, value.problem, member.security)


def _root(wid: str, result: NodeResult, problem: Problem | None, security: Security | None) -> _Root:
    reason = problem.message.strip() if problem else ""
    cause = _Cause(
        workflow_id=wid,
        source_node_id=(problem.node_id if problem else None) or result.node_id,
        code=problem.code if problem else result.status,
        field=problem.field if problem else None,
        formula_id=problem.formula_id if problem else None,
        output=problem.output if problem else None,
        function=problem.function if problem else None,
        reason=reason or f"节点状态：{result.status}",
    )
    return cause, security
