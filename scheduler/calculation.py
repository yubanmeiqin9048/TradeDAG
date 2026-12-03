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

from contracts.common import PositionKey, Problem, Rejected, Security, Subject, deadline_after
from contracts.data import History, InputSpec, Quote, SecurityFacts, Stamp
from contracts.formulas import FormulaInputs, FormulaSnapshot, PositionContext
from contracts.workflows import FilterNode, Member, SortNode
from scheduler.collections import evaluate_conditions, rank
from scheduler.commands import WorkflowCommands
from scheduler.graph import uses
from scheduler.store import dump, identity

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
            self.deadline = min(self.deadline, deadline_after(stamp.received_at, ttl))


def calculate(
    service: WorkflowCommands,
    node_id: str,
    config: FilterNode | SortNode,
    rows: tuple[Member, ...],
    snapshots: dict[str, FormulaSnapshot],
    cache: dict[tuple, dict[str, float]],
    evidence: Evidence,
    ttl: int,
    check: Callable[[], None],
) -> tuple[Member, ...]:
    """
    固定输入并完成整批处理后交付；单成员不可计算单独留据，公共失败仍抛出。缓存由单轮独占。
    """
    needed = uses(config) if isinstance(config, FilterNode) else tuple(t.use for t in config.terms if t.weight)
    active = [snapshots[k] for k in dict.fromkeys(dump(u) for u in needed)]
    now = service.clock.now()
    day = now.astimezone(BEIJING).date()
    history: dict[tuple[Security, InputSpec], History] = {}
    contexts: dict[tuple, PositionContext] = {}
    facts: dict[tuple[Security, tuple[str, ...]], SecurityFacts | Problem] = {}
    fixed: dict[tuple[str, Subject], FormulaInputs] = {}
    skipped = {m.subject: m for m in rows if m.problem is not None}
    member_evidence = {m.subject: Evidence(evidence.deadline) for m in rows}
    dependencies = {snap.snapshot_id: service.formulas.dependencies(snap.definition, snap.use) for snap in active}

    def reject_member(snap: FormulaSnapshot, member: Member, exc: Rejected) -> None:
        sub = member.subject
        sec = sub.security if isinstance(sub, PositionKey) else sub
        problem = replace(
            exc.problem,
            node_id=node_id,
            subject=sub,
            formula_id=snap.use.formula_id,
            output=exc.problem.output or (snap.use.outputs[0] if len(snap.use.outputs) == 1 else None),
        )
        if exc.problem.code in {"history_short", "warmup_short"} or (
            exc.problem.code in {"missing_input", "expired"} and exc.problem.subject in (sub, sec)
        ):
            skipped[sub] = replace(member, problem=problem)
        else:
            raise Rejected(problem) from exc

    # 历史和辅助事实先固定，实时快照最后合批，避免长历史读取消耗报价有效期。
    for snap in active:
        dep = dependencies[snap.snapshot_id]
        pending = [m for m in rows if m.subject not in skipped]
        securities = tuple(
            dict.fromkeys(m.subject.security if isinstance(m.subject, PositionKey) else m.subject for m in pending)
        )
        if dep.fact_fields and securities:
            needed = tuple(sec for sec in securities if (sec, dep.fact_fields) not in facts)
            if needed:
                check()
                try:
                    collected = service.market.facts_many(needed, evidence.deadline, fields=dep.fact_fields)
                except Rejected as exc:
                    raise Rejected(replace(exc.problem, node_id=node_id, formula_id=snap.use.formula_id)) from exc
                facts.update(((sec, dep.fact_fields), value) for sec, value in collected.items())
        for m in pending:
            check()
            sub = m.subject
            sec = sub.security if isinstance(sub, PositionKey) else sub
            proof = member_evidence[sub]
            h = f = None
            try:
                if dep.fact_fields:
                    value = facts[sec, dep.fact_fields]
                    if isinstance(value, Problem):
                        raise Rejected(value)
                    f = value
                    proof.add(f.stamp)
                    if f.finance_stamp:
                        proof.add(f.finance_stamp)
                if dep.history_fields or dep.minimum_bars:
                    hk = (sec, snap.use.inputs)
                    if hk not in history:
                        history[hk] = service.market.history(sec, snap.use.inputs, now, evidence.deadline)
                    h = history[hk]
                    proof.add(h.stamp, ttl if any(not b.complete for b in h.bars) else None)
                fixed[snap.snapshot_id, sub] = FormulaInputs(sub, h, None, None, f)
            except Rejected as exc:
                reject_member(snap, m, exc)

    current_fields = tuple(
        sorted(
            {field for dep in dependencies.values() for field in dep.current_fields}
            | ({"last"} if any("return_pct" in dep.position_fields for dep in dependencies.values()) else set())
        )
    )
    quote_inputs: dict[Security, Quote | Problem] = {}
    if current_fields:
        securities = tuple(
            dict.fromkeys(
                m.subject.security if isinstance(m.subject, PositionKey) else m.subject
                for m in rows
                if m.subject not in skipped
            )
        )
        if securities:
            check()
            try:
                quote_inputs = service.market.quote_many(securities, evidence.deadline, fields=current_fields)
            except Rejected as exc:
                quote_snapshot = next(
                    snap
                    for snap in active
                    if dependencies[snap.snapshot_id].current_fields
                    or "return_pct" in dependencies[snap.snapshot_id].position_fields
                )
                raise Rejected(replace(exc.problem, node_id=node_id, formula_id=quote_snapshot.use.formula_id)) from exc

    for snap in active:
        dep = dependencies[snap.snapshot_id]
        for m in rows:
            check()
            sub = m.subject
            if sub in skipped:
                continue
            sec = sub.security if isinstance(sub, PositionKey) else sub
            proof = member_evidence[sub]
            q = p = None
            try:
                needs_return = "return_pct" in dep.position_fields
                if dep.current_fields or needs_return:
                    value = quote_inputs[sec]
                    if isinstance(value, Problem):
                        raise Rejected(value)
                    q = value
                    live = needs_return or bool(
                        set(dep.current_fields) & {"last", "change_pct", "high", "low", "volume_shares", "amount"}
                    )
                    proof.add(q.stamp, ttl if live else None)
                if dep.position_fields:
                    if not isinstance(sub, PositionKey):
                        raise Rejected(Problem("missing_input", "候选没有持仓上下文"))
                    ck = (sub, q.last if q and needs_return else None, "held_days" in dep.position_fields)
                    if ck not in contexts:
                        with service.uow.read() as tx:
                            contexts[ck] = service.ledger.context(tx, sub, day, ck[1], need_held_days=ck[2])
                        proof.add(Stamp(identity(), service.clock.now(), None, day, "ledger.context"))
                    p = contexts[ck]
                fixed[snap.snapshot_id, sub] = replace(fixed[snap.snapshot_id, sub], current=q, position=p)
            except Rejected as exc:
                reject_member(snap, m, exc)

    def remaining_deadline() -> datetime:
        return min([evidence.deadline] + [p.deadline for sub, p in member_evidence.items() if sub not in skipped])

    input_deadline = remaining_deadline()

    def check_inputs() -> None:
        check()
        if service.clock.now() >= input_deadline:
            raise Rejected(Problem("expired", "固定输入在计算前已过期"))

    names: dict[Security, str] = {}
    for (security, _), value in facts.items():
        if isinstance(value, SecurityFacts) and value.name:
            names.setdefault(security, value.name)
    lookup_name = getattr(service.market, "cached_name", None)
    with _slot(check_inputs):
        result = []
        for m in rows:
            if m.subject in skipped:
                continue
            outputs = m.outputs.copy()
            for snap in active:
                check_inputs()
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
                        if not all(isfinite(v) for v in value.values()):
                            raise Rejected(Problem("overflow", "公式结果不是有限数值"))
                    except Rejected as exc:
                        problem = replace(
                            exc.problem,
                            node_id=node_id,
                            subject=m.subject,
                            formula_id=snap.use.formula_id,
                            output=exc.problem.output or (snap.use.outputs[0] if len(snap.use.outputs) == 1 else None),
                        )
                        if problem.code not in {
                            "missing_input",
                            "history_short",
                            "warmup_short",
                            "division_by_zero",
                            "overflow",
                        }:
                            raise Rejected(problem) from exc
                        skipped[m.subject] = replace(m, outputs=outputs, problem=problem)
                        input_deadline = remaining_deadline()
                        break
                    cache[key] = value
                outputs[snap.snapshot_id] = cache[key]
            if m.subject not in skipped:
                sec = m.subject.security if isinstance(m.subject, PositionKey) else m.subject
                name = m.name
                if name is None:
                    name = names.get(sec)
                    if name is None and callable(lookup_name):
                        resolved = lookup_name(sec)
                        if isinstance(resolved, str) and resolved:
                            name = resolved
                result.append(replace(m, outputs=outputs, name=name))
                proof = member_evidence[m.subject]
                evidence.deadline = min(evidence.deadline, proof.deadline)
                evidence.stamps.update(proof.stamps)
        check_inputs()
        if isinstance(config, FilterNode):
            computed = evaluate_conditions(config, tuple(result), snapshots)
        else:
            computed = rank(node_id, config, tuple(result), snapshots)
        return computed + tuple(skipped[m.subject] for m in rows if m.subject in skipped)
