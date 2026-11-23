"""
按节点固定所需完整输入，再进入单进程共享计算位置；仅同轮复用完全相同计算。
"""

from collections import deque
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from math import isfinite
from threading import Condition

from contracts.workbench.common import PositionKey, Problem, Rejected, Security, Subject
from contracts.workbench.data import History, InputSpec, Quote, SecurityFacts, Stamp
from contracts.workbench.formulas import FormulaInputs, FormulaSnapshot, PositionContext
from contracts.workbench.workflows import FilterNode, Member, SortNode
from factors.workbench.language import FINANCIAL_FIELDS
from scheduler.workbench.collections import evaluate_conditions, rank
from scheduler.workbench.commands import WorkflowCommands
from scheduler.workbench.graph import uses
from scheduler.workbench.store import dump, identity

BEIJING = timezone(timedelta(hours=8))
_CONDITION = Condition()
_QUEUE: deque[object] = deque()


@contextmanager
def _slot(check: Callable[[], None]) -> Generator[None]:
    ticket = object()
    with _CONDITION:
        _QUEUE.append(ticket)
    try:
        with _CONDITION:
            while _QUEUE[0] is not ticket:
                check()
                _CONDITION.wait(0.1)
        check()
        yield
    finally:
        with _CONDITION:
            _QUEUE.remove(ticket)
            _CONDITION.notify_all()


@dataclass
class Evidence:
    """
    原绝对期限只可缩短；以输入标识去重保留沿途采集依据。
    """

    deadline: datetime
    stamps: dict[str, Stamp] = field(default_factory=dict)

    def add(self, stamp: Stamp, ttl: int | None = None) -> None:
        """
        仅实时输入按实际接收时点限制期限。
        """
        self.stamps[stamp.input_id] = stamp
        if ttl is not None:
            self.deadline = min(self.deadline, stamp.received_at + timedelta(seconds=ttl))


def calculate(
    service: WorkflowCommands,
    node_id: str,
    config: FilterNode | SortNode,
    rows: tuple[Member, ...],
    snapshots: dict[str, FormulaSnapshot],
    cache: dict[tuple, float],
    evidence: Evidence,
    ttl: int,
    check: Callable[[], None],
) -> tuple[Member, ...]:
    """
    在全部成员采集完成后计算；失败不交付任何部分集合。缓存由单轮独占。
    """
    needed = uses(config) if isinstance(config, FilterNode) else tuple(t.use for t in config.terms if t.weight)
    active = [snapshots[k] for k in dict.fromkeys(dump(u) for u in needed)]
    now = service.clock.now()
    day = now.astimezone(BEIJING).date()
    quotes: dict[Security, Quote] = {}
    history: dict[tuple[Security, InputSpec], History] = {}
    contexts: dict[tuple, PositionContext] = {}
    facts: dict[tuple[Security, bool], SecurityFacts] = {}
    fixed: dict[tuple[str, Subject], FormulaInputs] = {}
    for snap in active:
        dep = service.formulas.dependencies(snap.definition, snap.use)
        for m in rows:
            check()
            sub = m.subject
            sec = sub.security if isinstance(sub, PositionKey) else sub
            h = q = p = f = None
            try:
                if dep.fact_fields:
                    financial = bool(set(dep.fact_fields) & FINANCIAL_FIELDS)
                    fk = (sec, financial)
                    if fk not in facts:
                        facts[fk] = (
                            service.market.facts(sec, evidence.deadline, financial=True)
                            if financial
                            else service.market.facts(sec, evidence.deadline)
                        )
                    f = facts[fk]
                    evidence.add(f.stamp)
                    if f.finance_stamp:
                        evidence.add(f.finance_stamp)
                if dep.history_fields or dep.minimum_bars:
                    hk = (sec, snap.use.inputs)
                    if hk not in history:
                        history[hk] = service.market.history(sec, snap.use.inputs, now, evidence.deadline)
                    h = history[hk]
                    evidence.add(h.stamp, ttl if any(not b.complete for b in h.bars) else None)
                needs_return = "return_pct" in dep.position_fields
                if dep.current_fields or needs_return:
                    if sec not in quotes:
                        quotes[sec] = service.market.quote(sec, evidence.deadline)
                    q = quotes[sec]
                    live = needs_return or bool(
                        set(dep.current_fields) & {"last", "change_pct", "high", "volume_shares", "amount"}
                    )
                    evidence.add(q.stamp, ttl if live else None)
                if dep.position_fields:
                    if not isinstance(sub, PositionKey):
                        raise Rejected(Problem("missing_input", "候选没有持仓上下文"))
                    ck = (sub, q.last if q and needs_return else None, "held_days" in dep.position_fields)
                    if ck not in contexts:
                        with service.uow.read() as tx:
                            contexts[ck] = service.ledger.context(tx, sub, day, ck[1], need_held_days=ck[2])
                        evidence.add(Stamp(identity(), service.clock.now(), None, day, "ledger.context"))
                    p = contexts[ck]
                fixed[snap.snapshot_id, sub] = FormulaInputs(sub, h, q, p, f)
            except Rejected as exc:
                raise Rejected(
                    replace(exc.problem, subject=sub, formula_id=snap.use.formula_id, output=snap.use.output)
                ) from exc
    with _slot(check):
        result = []
        for m in rows:
            outputs = m.outputs.copy()
            for snap in active:
                check()
                i = fixed[snap.snapshot_id, m.subject]
                key = (
                    snap.snapshot_id,
                    m.subject,
                    i.history.stamp.input_id if i.history else None,
                    i.current.stamp.input_id if i.current else None,
                    i.position,
                    i.facts,
                )
                if key not in cache:
                    try:
                        value = service.formulas.evaluate(snap, i)
                        if not isfinite(value):
                            raise Rejected(Problem("overflow", "公式结果不是有限数值"))
                    except Rejected as exc:
                        raise Rejected(
                            replace(
                                exc.problem, subject=m.subject, formula_id=snap.use.formula_id, output=snap.use.output
                            )
                        ) from exc
                    cache[key] = value
                outputs[snap.snapshot_id] = cache[key]
            result.append(replace(m, outputs=outputs))
        check()
        if isinstance(config, FilterNode):
            return evaluate_conditions(config, tuple(result), snapshots)
        return rank(node_id, config, tuple(result), snapshots)
