"""
按节点固定所需完整输入后求值；仅同轮复用完全相同计算。
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import cast

from contracts.common import PositionKey, Problem, Rejected, Security, Subject, deadline_after
from contracts.data import History, InputSpec, Quote, SecurityFacts, Stamp
from contracts.formulas import Dependencies, FormulaInputs, FormulaSnapshot, PositionContext
from contracts.workflows import ROUTE_OTHER_PORT_ID, FormulaCondition, Member, RouteNode, SortNode
from scheduler.collections import evaluate_rule, rank
from scheduler.commands import WorkflowCommands
from scheduler.store import dump, identity

BEIJING = timezone(timedelta(hours=8))


type CalculationCache = dict[tuple, dict[str, float] | bool]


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


@dataclass(frozen=True)
class RouteCalculation:
    """
    条件分流单次计算的按出口归属结果与成员级不可计算清单。
    """

    by_port: dict[str, tuple[Member, ...]]
    skipped: tuple[Member, ...]
    incomputable: tuple[Member, ...] = ()
    upstream_skipped: tuple[Member, ...] = ()


class _BatchEvaluator:
    """
    单节点单轮批处理求值器：在节点内复用历史、事实、实时报价与持仓上下文，隔离成员级不可计算错误并立即上抛公共失败。
    """

    def __init__(
        self,
        service: WorkflowCommands,
        node_id: str,
        rows: tuple[Member, ...],
        cache: CalculationCache,
        evidence: Evidence,
        ttl: int,
        check: Callable[[], None],
    ) -> None:
        self.service = service
        self.node_id = node_id
        self.cache = cache
        self.evidence = evidence
        self.ttl = ttl
        self.check = check
        self.now = service.clock.now()
        self.day = self.now.astimezone(BEIJING).date()
        self.history: dict[tuple[Security, InputSpec], History] = {}
        self.contexts: dict[tuple, PositionContext] = {}
        self.facts: dict[tuple[Security, tuple[str, ...]], SecurityFacts | Problem] = {}
        self.quotes: dict[Security, tuple[frozenset[str], Quote | Problem]] = {}
        self.dependencies: dict[str, Dependencies] = {}
        self.names: dict[Security, str] = {}
        self.skipped: dict[Subject, Member] = {m.subject: m for m in rows if m.problem is not None}
        self.member_evidence: dict[Subject, Evidence] = {m.subject: Evidence(evidence.deadline) for m in rows}
        self.matched: dict[tuple[Subject, str], bool] = {}

    def _reject_member(self, snap: FormulaSnapshot, member: Member, exc: Rejected) -> None:
        sub = member.subject
        sec = sub.security if isinstance(sub, PositionKey) else sub
        problem = replace(
            exc.problem,
            node_id=self.node_id,
            subject=sub,
            formula_id=snap.use.formula_id,
            output=exc.problem.output or (snap.use.outputs[0] if len(snap.use.outputs) == 1 else None),
        )
        if exc.problem.code in {"history_short", "warmup_short"} or (
            exc.problem.code in {"missing_input", "expired"} and exc.problem.subject in (sub, sec)
        ):
            self.skipped[sub] = replace(member, problem=problem)
        else:
            raise Rejected(problem) from exc

    def _check_deadline(self, deadline: datetime) -> None:
        self.check()
        if self.service.clock.now() >= deadline:
            raise Rejected(Problem("expired", "固定输入在计算前已过期"))

    def run_snapshots(self, rows: list[Member], active: list[FormulaSnapshot]) -> list[Member]:
        """
        对当前待判成员按批次拉取所需输入并计算指定公式快照，返回未发生不可计算错误的更新后成员列表。
        """
        if not rows:
            return []
        if not active:
            result = []
            for m in rows:
                if m.subject in self.skipped:
                    continue
                sec = m.subject.security if isinstance(m.subject, PositionKey) else m.subject
                name = m.name or self.names.get(sec) or self.service.market.cached_name(sec)
                result.append(replace(m, name=name))
            return result

        for snap in active:
            if snap.snapshot_id not in self.dependencies:
                self.dependencies[snap.snapshot_id] = self.service.formulas.dependencies(snap.definition, snap.use)

        fixed: dict[tuple[str, Subject], FormulaInputs] = {}

        # 历史和辅助事实先固定，实时快照最后合批，避免长历史读取消耗报价有效期。
        for snap in active:
            dep = self.dependencies[snap.snapshot_id]
            pending = [m for m in rows if m.subject not in self.skipped]
            securities = tuple(
                dict.fromkeys(m.subject.security if isinstance(m.subject, PositionKey) else m.subject for m in pending)
            )
            if dep.fact_fields and securities:
                needed_facts = tuple(sec for sec in securities if (sec, dep.fact_fields) not in self.facts)
                if needed_facts:
                    self.check()
                    try:
                        collected = self.service.market.facts_many(
                            needed_facts, self.evidence.deadline, fields=dep.fact_fields
                        )
                    except Rejected as exc:
                        raise Rejected(
                            replace(exc.problem, node_id=self.node_id, formula_id=snap.use.formula_id)
                        ) from exc
                    self.facts.update(((sec, dep.fact_fields), value) for sec, value in collected.items())
            for m in pending:
                self.check()
                sub = m.subject
                sec = sub.security if isinstance(sub, PositionKey) else sub
                proof = self.member_evidence[sub]
                h = f = None
                try:
                    if dep.fact_fields:
                        value = self.facts[sec, dep.fact_fields]
                        if isinstance(value, Problem):
                            raise Rejected(value)
                        f = value
                        proof.add(f.stamp)
                        if f.finance_stamp:
                            proof.add(f.finance_stamp)
                    if dep.history_fields or dep.minimum_bars:
                        hk = (sec, snap.use.inputs)
                        if hk not in self.history:
                            self.history[hk] = self.service.market.history(
                                sec, snap.use.inputs, self.now, self.evidence.deadline
                            )
                        h = self.history[hk]
                        proof.add(h.stamp, self.ttl if any(not b.complete for b in h.bars) else None)
                    fixed[snap.snapshot_id, sub] = FormulaInputs(sub, h, None, None, f)
                except Rejected as exc:
                    self._reject_member(snap, m, exc)

        active_deps = [self.dependencies[snap.snapshot_id] for snap in active]
        current_fields = tuple(
            sorted(
                {field for dep in active_deps for field in dep.current_fields}
                | ({"last"} if any("return_pct" in dep.position_fields for dep in active_deps) else set())
            )
        )
        if current_fields:
            need_field_set = frozenset(current_fields)
            securities = tuple(
                dict.fromkeys(
                    m.subject.security if isinstance(m.subject, PositionKey) else m.subject
                    for m in rows
                    if m.subject not in self.skipped
                )
            )
            missing_secs = tuple(
                sec for sec in securities if sec not in self.quotes or not need_field_set.issubset(self.quotes[sec][0])
            )
            if missing_secs:
                self.check()
                try:
                    collected_quotes = self.service.market.quote_many(
                        missing_secs, self.evidence.deadline, fields=current_fields
                    )
                except Rejected as exc:
                    quote_snapshot = next(
                        snap
                        for snap in active
                        if self.dependencies[snap.snapshot_id].current_fields
                        or "return_pct" in self.dependencies[snap.snapshot_id].position_fields
                    )
                    raise Rejected(
                        replace(exc.problem, node_id=self.node_id, formula_id=quote_snapshot.use.formula_id)
                    ) from exc
                for sec, q_val in collected_quotes.items():
                    self.quotes[sec] = (need_field_set, q_val)

        for snap in active:
            dep = self.dependencies[snap.snapshot_id]
            for m in rows:
                self.check()
                sub = m.subject
                if sub in self.skipped:
                    continue
                sec = sub.security if isinstance(sub, PositionKey) else sub
                proof = self.member_evidence[sub]
                q = p = None
                try:
                    needs_return = "return_pct" in dep.position_fields
                    if dep.current_fields or needs_return:
                        _, value = self.quotes[sec]
                        if isinstance(value, Problem):
                            raise Rejected(value)
                        q = value
                        live = needs_return or bool(
                            set(dep.current_fields) & {"last", "change_pct", "high", "low", "volume_shares", "amount"}
                        )
                        proof.add(q.stamp, self.ttl if live else None)
                    if dep.position_fields:
                        # 保存图时已拒绝候选路径引用持仓字段，这里的成员必然是持仓。
                        ck = (
                            cast(PositionKey, sub),
                            q.last if q and needs_return else None,
                            "held_days" in dep.position_fields,
                        )
                        if ck not in self.contexts:
                            with self.service.uow.read() as tx:
                                self.contexts[ck] = self.service.ledger.context(
                                    tx, ck[0], self.day, ck[1], need_held_days=ck[2]
                                )
                            proof.add(Stamp(identity(), self.service.clock.now(), None, self.day, "ledger.context"))
                        p = self.contexts[ck]
                    fixed[snap.snapshot_id, sub] = replace(fixed[snap.snapshot_id, sub], current=q, position=p)
                except Rejected as exc:
                    self._reject_member(snap, m, exc)

        for (security, _), value in self.facts.items():
            if isinstance(value, SecurityFacts) and value.name:
                self.names.setdefault(security, value.name)

        result: list[Member] = []
        for m in rows:
            if m.subject in self.skipped:
                continue
            proof = self.member_evidence[m.subject]
            member_deadline = min(self.evidence.deadline, proof.deadline)
            outputs = m.outputs.copy()
            for snap in active:
                self._check_deadline(member_deadline)
                i = fixed[snap.snapshot_id, m.subject]
                key = (
                    snap.snapshot_id,
                    m.subject,
                    i.history.stamp.input_id if i.history else None,
                    i.current.stamp.input_id if i.current else None,
                    i.position,
                    i.facts,
                )
                if key not in self.cache:
                    try:
                        value = (
                            self.service.formulas.evaluate(snap, i)
                            if snap.use.outputs
                            else self.service.formulas.matches(snap, i)
                        )
                    except Rejected as exc:
                        problem = replace(
                            exc.problem,
                            node_id=self.node_id,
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
                        self.skipped[m.subject] = replace(m, outputs=outputs, problem=problem)
                        break
                    self.cache[key] = value
                value = self.cache[key]
                if isinstance(value, bool):
                    self.matched[m.subject, snap.snapshot_id] = value
                else:
                    outputs[snap.snapshot_id] = value
            if m.subject not in self.skipped:
                sec = m.subject.security if isinstance(m.subject, PositionKey) else m.subject
                name = m.name or self.names.get(sec) or self.service.market.cached_name(sec)
                result.append(replace(m, outputs=outputs, name=name))
        return result

    def finalize_evidence(self, valid_subjects: Iterable[Subject]) -> None:
        """
        仅将最终有效计算成员的输入依据并入节点证据，避免不可计算成员的旧报价误缩短有效成员期限。
        """
        for sub in valid_subjects:
            proof = self.member_evidence[sub]
            self.evidence.deadline = min(self.evidence.deadline, proof.deadline)
            self.evidence.stamps.update(proof.stamps)
        self._check_deadline(self.evidence.deadline)


def calculate_route(
    service: WorkflowCommands,
    node_id: str,
    config: RouteNode,
    rows: tuple[Member, ...],
    snapshots: dict[str, FormulaSnapshot],
    cache: CalculationCache,
    evidence: Evidence,
    ttl: int,
    check: Callable[[], None],
    *,
    rank_data_backed: bool = True,
) -> RouteCalculation:
    """
    按规则优先级对每个成员执行互斥条件分流：首个明确满足即确定归属并停止后续匹配；
    规则发生不可计算时立即隔离该成员并保留原因，绝不落入后续规则或兜底「其他」；
    全部规则明确为否才进入「其他」。仅独立非纯常量条件得出明确结果时才解除受限成员的交易资格限制；
    缓存由单轮独占，公共失败立即抛出。

    :param service: 工作流命令服务（提供时钟、行情、公式与账本只读访问）。
    :param node_id: 当前条件分流节点标识。
    :param config: 条件分流节点配置。
    :param rows: 上游输入的成员元组（含可能已不可计算的成员）。
    :param snapshots: 本轮公式引用规范键到公式快照的映射。
    :param cache: 单轮独占的计算缓存。
    :param evidence: 节点输入证据累加器。
    :param ttl: 实时输入的有效秒数。
    :param check: 中断与截止时间检查回调。
    :param rank_data_backed: 上游携带的排序名次或评分是否基于非纯常量数据因子。
    :return: 按出口端口分组的确定归属成员及成员级不可计算清单。
    """
    evaluator = _BatchEvaluator(service, node_id, rows, cache, evidence, ttl, check)
    upstream_subjects = {m.subject for m in rows if m.problem is not None}
    routed: dict[str, list[Member]] = {rule.port_id: [] for rule in config.rules}
    routed[ROUTE_OTHER_PORT_ID] = []
    undecided = [m for m in rows if m.subject not in evaluator.skipped]
    lifted_other: set[Subject] = set()
    for rule in config.rules:
        if not undecided:
            break
        needed = tuple(c.use for c in rule.conditions if isinstance(c, FormulaCondition))
        active = [snapshots[k] for k in dict.fromkeys(dump(u) for u in needed)]
        evaluated = evaluator.run_snapshots(undecided, active)
        real_flags = []
        for cond in rule.conditions:
            if isinstance(cond, FormulaCondition):
                snap = snapshots[dump(cond.use)]
                dep = evaluator.dependencies.get(snap.snapshot_id)
                if dep is None:
                    dep = service.formulas.dependencies(snap.definition, snap.use)
                    evaluator.dependencies[snap.snapshot_id] = dep
                real_flags.append(not (isinstance(dep, Dependencies) and dep.constant_only))
            else:
                real_flags.append(rank_data_backed)
        passed, not_passed = evaluate_rule(
            rule,
            tuple(evaluated),
            snapshots,
            evaluator.matched,
            real_flags=real_flags,
            lifted_other=lifted_other,
        )
        routed[rule.port_id].extend(passed)
        undecided = list(not_passed)
    routed[ROUTE_OTHER_PORT_ID].extend(
        replace(m, trade_restricted=m.trade_restricted and m.subject not in lifted_other) for m in undecided
    )
    valid_subjects = [m.subject for members in routed.values() for m in members]
    evaluator.finalize_evidence(valid_subjects)
    skipped_ordered = tuple(evaluator.skipped[m.subject] for m in rows if m.subject in evaluator.skipped)
    incomputable_ordered = tuple(
        evaluator.skipped[m.subject]
        for m in rows
        if m.subject in evaluator.skipped and m.subject not in upstream_subjects
    )
    upstream_ordered = tuple(evaluator.skipped[m.subject] for m in rows if m.subject in upstream_subjects)
    return RouteCalculation(
        by_port={port_id: tuple(members) for port_id, members in routed.items()},
        skipped=skipped_ordered,
        incomputable=incomputable_ordered,
        upstream_skipped=upstream_ordered,
    )


def calculate(
    service: WorkflowCommands,
    node_id: str,
    config: SortNode,
    rows: tuple[Member, ...],
    snapshots: dict[str, FormulaSnapshot],
    cache: CalculationCache,
    evidence: Evidence,
    ttl: int,
    check: Callable[[], None],
) -> tuple[Member, ...]:
    """
    为排序节点固定输入并完成整批计算后交付；单成员不可计算单独留据，公共失败仍抛出。缓存由单轮独占。
    """
    needed = tuple(t.use for t in config.terms if t.weight)
    active = [snapshots[k] for k in dict.fromkeys(dump(u) for u in needed)]
    evaluator = _BatchEvaluator(service, node_id, rows, cache, evidence, ttl, check)
    undecided = [m for m in rows if m.subject not in evaluator.skipped]
    valid = evaluator.run_snapshots(undecided, active)
    evaluator.finalize_evidence(m.subject for m in valid)
    computed = rank(node_id, config, tuple(valid), snapshots)
    return computed + tuple(evaluator.skipped[m.subject] for m in rows if m.subject in evaluator.skipped)
