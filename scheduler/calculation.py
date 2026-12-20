"""
按节点固定所需完整输入后求值；仅同轮复用完全相同计算。
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
from math import isfinite
from typing import cast

from contracts.common import BEIJING, PositionKey, Problem, Rejected, Security, Subject, deadline_after
from contracts.data import DragonBoard, History, InputSpec, LimitEvents, Quote, SecurityFacts, Stamp
from contracts.formulas import Dependencies, FormulaInputs, FormulaSnapshot, FormulaUse, PositionContext
from contracts.ledger import Position
from contracts.workflows import (
    ROUTE_INCOMPUTABLE_PORT_ID,
    ROUTE_OTHER_PORT_ID,
    CompareCondition,
    Comparison,
    ComparisonMeasurement,
    ConditionEvaluation,
    ConditionGroup,
    ConditionNode,
    ConditionStatus,
    ConstantOperand,
    FieldOperand,
    FormulaCondition,
    FormulaOperand,
    Member,
    MemberHolding,
    NumericOperand,
    RouteNode,
    RuleEvaluation,
    ScalarOperand,
    SortNode,
    iter_conditions,
)
from factors.holding import holding_peak
from market.calendar import closed_session_cutoff
from scheduler.collections import compare_value, not_evaluated_tree, rank
from scheduler.commands import WorkflowCommands
from scheduler.condition_history import RawRouteDecision, RouteGatingInput
from scheduler.graph import uses
from scheduler.store import dump, identity

_LIVE_QUOTE_FIELDS = frozenset({"last", "change_pct", "high", "low", "volume_shares", "amount"})
_MEMBER_EVAL_ERROR_CODES = frozenset({"missing_input", "history_short", "warmup_short", "division_by_zero", "overflow"})


@dataclass
class RoundCache:
    """
    单轮独占的因子计算与采集输入复用缓存；仅在同一轮内跨规则、跨分流节点与排序节点共享，
    按成员主体与持仓上下文、输入证据、公式定义快照、参数及输出严格隔离。
    """

    values: dict[tuple, float | bool] = field(default_factory=dict)
    history: dict[tuple[Security, InputSpec], History | Problem] = field(default_factory=dict)
    facts: dict[Security, list[tuple[frozenset[str], SecurityFacts | Problem]]] = field(default_factory=dict)
    quotes: dict[Security, list[tuple[frozenset[str], Quote | Problem]]] = field(default_factory=dict)
    contexts: dict[tuple[PositionKey, date, Decimal | None, bool], tuple[PositionContext, Stamp]] = field(
        default_factory=dict
    )
    dependencies: dict[tuple[str, tuple[tuple[str, float], ...], InputSpec, tuple[str, ...]], Dependencies] = field(
        default_factory=dict
    )
    formula_keys: dict[str, tuple[str, tuple[tuple[str, float], ...]]] = field(default_factory=dict)
    limit_events: dict[tuple[date, ...], LimitEvents] = field(default_factory=dict)
    closing_events: dict[tuple[Security, tuple[date, ...]], LimitEvents] = field(default_factory=dict)
    boards: dict[date, DragonBoard] = field(default_factory=dict)
    unit_positions: dict[str, tuple[dict[Security, Position], Stamp]] = field(default_factory=dict)


def _position_subject(member: Member) -> PositionKey | None:
    if isinstance(member.subject, PositionKey):
        return member.subject
    if len(member.unit_ids) == 1:
        return PositionKey(member.unit_ids[0], member.security)
    if len(member.holdings) == 1:
        return PositionKey(member.holdings[0].unit_id, member.security)
    return None


def _iter_route_operands(config: RouteNode) -> Iterable[NumericOperand]:
    for rule in config.rules:
        for cond in iter_conditions(rule.condition):
            if isinstance(cond, CompareCondition):
                yield cond.left
                yield cond.comparison.threshold
                if cond.comparison.upper is not None:
                    yield cond.comparison.upper
            else:
                for comparison in cond.comparisons.values():
                    yield comparison.threshold
                    if comparison.upper is not None:
                        yield comparison.upper


def _route_uses_position_fields(
    service: WorkflowCommands, config: RouteNode, snapshots: dict[str, FormulaSnapshot]
) -> bool:
    for op in _iter_route_operands(config):
        if isinstance(op, FieldOperand) and op.namespace == "position" and op.unit_scope == "current":
            return True
    for use in uses(config):
        snap = snapshots.get(dump(use))
        if snap is None:
            continue
        dep = service.formulas.dependencies(snap.definition, snap.use)
        if isinstance(dep, Dependencies) and dep.position_fields:
            return True
    return False


def _collapse_by_security(members: Iterable[Member]) -> tuple[Member, ...]:
    grouped: dict[Security, list[Member]] = {}
    for member in members:
        grouped.setdefault(member.security, []).append(member)
    collapsed: list[Member] = []
    for sec, items in grouped.items():
        first = items[0]
        passing_units = tuple(sorted({uid for item in items for uid in item.unit_ids}))
        by_unit: dict[str, MemberHolding] = {}
        for item in items:
            for holding in item.holdings:
                by_unit.setdefault(holding.unit_id, holding)
        holdings = tuple(by_unit[uid] for uid in sorted(by_unit) if not passing_units or uid in passing_units)
        collapsed.append(
            replace(
                first,
                subject=replace(sec, name=next((item.security.name for item in items if item.security.name), sec.name)),
                holdings=holdings,
                unit_ids=passing_units,
                shares=sum(h.shares for h in holdings) if holdings else None,
                source_ids=tuple(sorted({s for item in items for s in item.source_ids})),
                outputs={k: v for item in items for k, v in item.outputs.items()},
                trade_restricted=all(item.trade_restricted for item in items),
                problem=replace(first.problem, subject=sec) if first.problem is not None else None,
            )
        )
    return tuple(collapsed)


def _params_key(use: FormulaUse) -> tuple[tuple[str, float], ...]:
    return tuple(sorted((k, 0.0 if float(v) == 0.0 else float(v)) for k, v in use.parameters.items()))


@dataclass
class Evidence:
    """
    原绝对期限只可缩短；以输入标识去重保留沿途采集依据及生效截止原因。
    """

    deadline: datetime
    stamps: dict[str, Stamp] = field(default_factory=dict)
    deadline_reason: str = "本轮最长运行期限"

    def tighten(self, deadline: datetime, reason: str) -> None:
        if deadline < self.deadline:
            self.deadline = deadline
            self.deadline_reason = reason

    def merge(self, other: Evidence) -> None:
        self.tighten(other.deadline, other.deadline_reason)
        self.stamps.update(other.stamps)

    def add(self, stamp: Stamp, ttl: int | None = None) -> None:
        """
        仅实时输入按实际接收时点限制期限。
        """
        self.stamps[stamp.input_id] = stamp
        if ttl is not None:
            self.tighten(deadline_after(stamp.received_at, ttl), "实时结果有效期")


@dataclass(frozen=True)
class RouteCalculation:
    """
    条件分流单次计算的按出口归属结果与成员级不可计算清单。

    by_port 和 skipped_by_port 分别保存普通及兜底出口的确定成员和归属未知成员。
    incomputable 是本节点新产生的不可计算出口成员，upstream_skipped 只随带上游未知成员。
    skipped 按输入顺序汇总两类不可计算成员，每个成员只计一次，允许同时命中普通出口。
    """

    by_port: dict[str, tuple[Member, ...]]
    skipped: tuple[Member, ...]
    incomputable: tuple[Member, ...]
    upstream_skipped: tuple[Member, ...]
    skipped_by_port: dict[str, tuple[Member, ...]]
    gating: RouteGatingInput | None = None


@dataclass(frozen=True)
class _LeafResult:
    member: Member
    value: float | bool | None = None
    problem: Problem | None = None


@dataclass(frozen=True)
class _EvalOutcome:
    member: Member
    evaluation: ConditionEvaluation
    data_backed: bool = False


@dataclass
class _RouteDecision:
    """
    一个输入成员的累计判断。每个命中出口单独记录是否有真实数据支持解除交易限制。
    """

    member: Member
    evaluations: list[RuleEvaluation] = field(default_factory=list)
    matched_data_backed: dict[str, bool] = field(default_factory=dict)
    unknowns: dict[str, Problem] = field(default_factory=dict)
    fallback_data_backed: bool = False
    matched_evidence: Evidence | None = None
    fallback_evidence: Evidence | None = None


def _merge_route_evidence(current: Evidence | None, proof: Evidence) -> Evidence:
    if current is None:
        return proof
    current.merge(proof)
    return current


class _BatchEvaluator:
    """
    单节点单轮批处理求值器：通过单轮共享的 RoundCache 跨规则、跨分流节点与排序节点复用历史、事实、
    实时报价、持仓上下文与因子输出，隔离成员级不可计算错误并立即上抛公共失败。
    """

    def __init__(
        self,
        service: WorkflowCommands,
        node_id: str,
        rows: tuple[Member, ...],
        cache: RoundCache,
        evidence: Evidence,
        ttl: int,
        check: Callable[[], None],
    ) -> None:
        self.service = service
        self.node_id = node_id
        self.round_cache = cache
        self.evidence = evidence
        self.ttl = ttl
        self.check = check
        self.now = service.clock.now()
        self.day = self.now.astimezone(BEIJING).date()
        self.dependencies: dict[str, Dependencies] = {}
        self.leaf_dependencies: dict[tuple[str, str | None], Dependencies] = {}
        self.skipped: dict[Subject, Member] = {m.subject: m for m in rows if m.problem is not None}
        self.member_evidence: dict[Subject, Evidence] = {
            m.subject: Evidence(evidence.deadline, deadline_reason=evidence.deadline_reason) for m in rows
        }

    def _formula_key(self, snap: FormulaSnapshot) -> tuple[str, tuple[tuple[str, float], ...]]:
        cached = self.round_cache.formula_keys.get(snap.snapshot_id)
        if cached is None:
            cached = dump(snap.definition), _params_key(snap.use)
            self.round_cache.formula_keys[snap.snapshot_id] = cached
        return cached

    def _get_dependencies(self, eval_snap: FormulaSnapshot) -> Dependencies:
        dk = (*self._formula_key(eval_snap), eval_snap.use.inputs, eval_snap.use.outputs)
        dep = self.round_cache.dependencies.get(dk)
        if dep is None:
            dep = self.service.formulas.dependencies(eval_snap.definition, eval_snap.use)
            self.round_cache.dependencies[dk] = dep
        return dep

    def _value_cache_key(
        self, eval_snap: FormulaSnapshot, output: str | None, subject: Subject, inputs: FormulaInputs
    ) -> tuple:
        cache_subject: Subject = (
            inputs.position.position
            if inputs.position is not None
            else (subject.security if isinstance(subject, PositionKey) else subject)
        )
        return (
            *self._formula_key(eval_snap),
            eval_snap.use.inputs,
            output,
            cache_subject,
            inputs.history.stamp.input_id if inputs.history else None,
            inputs.current.stamp.input_id if inputs.current else None,
            inputs.position,
            inputs.facts,
            inputs.limit_events.stamp.input_id if inputs.limit_events else None,
            tuple(board.stamp.input_id for board in inputs.dragon_boards),
        )

    def _lookup_facts(self, sec: Security, need: frozenset[str]) -> SecurityFacts | Problem | None:
        for fields, val in self.round_cache.facts.get(sec, ()):
            if isinstance(val, Problem):
                if fields.issubset(need):
                    return val
            elif need.issubset(fields):
                return val
        return None

    def _store_facts(self, sec: Security, fields: frozenset[str], val: SecurityFacts | Problem) -> None:
        entries = self.round_cache.facts.setdefault(sec, [])
        for idx, (existing_fields, _) in enumerate(entries):
            if existing_fields == fields:
                entries[idx] = (fields, val)
                break
        else:
            entries.append((fields, val))

    def _lookup_quote(self, sec: Security, need: frozenset[str]) -> Quote | Problem | None:
        for fields, val in self.round_cache.quotes.get(sec, ()):
            if isinstance(val, Problem):
                if fields.issubset(need):
                    return val
            elif need.issubset(fields):
                return val
        return None

    def _store_quote(self, sec: Security, fields: frozenset[str], val: Quote | Problem) -> None:
        entries = self.round_cache.quotes.setdefault(sec, [])
        for idx, (existing_fields, _) in enumerate(entries):
            if existing_fields == fields:
                entries[idx] = (fields, val)
                break
        else:
            entries.append((fields, val))

    def _get_history(self, sec: Security, spec: InputSpec, member: Member) -> History:
        hk = (sec, spec)
        if hk in self.round_cache.history:
            cached = self.round_cache.history[hk]
            if isinstance(cached, Problem):
                raise Rejected(cached)
            return cached
        try:
            history = self.service.market.history(sec, spec, self.now, self.evidence.deadline)
        except Rejected as exc:
            sub = member.subject
            if exc.problem.code in {"history_short", "warmup_short"} or (
                exc.problem.code in {"missing_input", "expired"} and exc.problem.subject in (sub, sec)
            ):
                self.round_cache.history[hk] = exc.problem
            raise
        self.round_cache.history[hk] = history
        return history

    def _get_context(
        self, sub: PositionKey, last: Decimal | None, need_held_days: bool, proof: Evidence
    ) -> PositionContext:
        ck = (sub, self.day, last, need_held_days)
        if ck not in self.round_cache.contexts:
            with self.service.uow.read() as tx:
                ctx = self.service.ledger.context(tx, sub, self.day, last, need_held_days=need_held_days)
            ctx_stamp = Stamp(identity(), self.service.clock.now(), None, self.day, "ledger.context")
            self.round_cache.contexts[ck] = (ctx, ctx_stamp)
        ctx, ctx_stamp = self.round_cache.contexts[ck]
        proof.add(ctx_stamp)
        return ctx

    def _get_unit_positions(self, unit_id: str, proof: Evidence) -> dict[Security, Position]:
        if unit_id not in self.round_cache.unit_positions:
            self.check()
            try:
                with self.service.uow.read() as tx:
                    positions = self.service.ledger.positions(tx, (unit_id,))
            except Rejected as exc:
                raise Rejected(replace(exc.problem, node_id=self.node_id)) from exc
            stamp = Stamp(identity(), self.service.clock.now(), None, self.day, "ledger.positions")
            self.round_cache.unit_positions[unit_id] = ({p.position.security: p for p in positions}, stamp)
        by_sec, stamp = self.round_cache.unit_positions[unit_id]
        proof.add(stamp, self.ttl)
        return by_sec

    def _classify_input_error(
        self, snap: FormulaSnapshot, member: Member, exc: Rejected, output: str | None = None
    ) -> Problem:
        sub = member.subject
        sec = sub.security if isinstance(sub, PositionKey) else sub
        default_output = output if output is not None else (snap.use.outputs[0] if len(snap.use.outputs) == 1 else None)
        problem = replace(
            exc.problem,
            node_id=self.node_id,
            subject=sub,
            formula_id=snap.use.formula_id,
            output=exc.problem.output or default_output,
        )
        if exc.problem.code in {"history_short", "warmup_short"} or (
            exc.problem.code in {"missing_input", "expired"}
            and (
                exc.problem.subject in (sub, sec)
                or (isinstance(exc.problem.subject, PositionKey) and exc.problem.subject.security == sec)
            )
        ):
            return problem
        raise Rejected(problem) from exc

    def _classify_eval_error(
        self, snap: FormulaSnapshot, subject: Subject, exc: Rejected, output: str | None = None
    ) -> Problem:
        problem = replace(
            exc.problem,
            node_id=self.node_id,
            subject=subject,
            formula_id=snap.use.formula_id,
            output=exc.problem.output or output,
        )
        if problem.code not in _MEMBER_EVAL_ERROR_CODES:
            raise Rejected(problem) from exc
        return problem

    def _reject_member(self, snap: FormulaSnapshot, member: Member, exc: Rejected) -> None:
        problem = self._classify_input_error(snap, member, exc)
        self.skipped[member.subject] = replace(member, problem=problem)

    def _fetch_facts_batch(
        self, rows: Iterable[Member], fact_fields: tuple[str, ...], formula_id: str | None = None
    ) -> None:
        if not fact_fields:
            return
        securities = tuple(
            dict.fromkeys(m.subject.security if isinstance(m.subject, PositionKey) else m.subject for m in rows)
        )
        if not securities:
            return
        fact_field_set = frozenset(fact_fields)
        needed = tuple(sec for sec in securities if self._lookup_facts(sec, fact_field_set) is None)
        if not needed:
            return
        self.check()
        try:
            collected = self.service.market.facts_many(needed, self.evidence.deadline, fields=fact_fields)
        except Rejected as exc:
            raise Rejected(replace(exc.problem, node_id=self.node_id, formula_id=formula_id)) from exc
        for sec, value in collected.items():
            self._store_facts(sec, fact_field_set, value)

    def _acquire_static_inputs(self, m: Member, dep: Dependencies, spec: InputSpec) -> FormulaInputs:
        self.check()
        sub = m.subject
        sec = sub.security if isinstance(sub, PositionKey) else sub
        proof = self.member_evidence[sub]
        h = f = None
        if dep.fact_fields:
            value = self._lookup_facts(sec, frozenset(dep.fact_fields))
            assert value is not None
            if isinstance(value, Problem):
                raise Rejected(value)
            f = value
            proof.add(f.stamp)
            if f.finance_stamp:
                proof.add(f.finance_stamp)
        if dep.history_fields or dep.minimum_bars:
            h = self._get_history(sec, spec, m)
            proof.add(h.stamp, self.ttl if any(not b.complete for b in h.bars) else None)
        events = None
        if dep.event_days:
            cutoff = closed_session_cutoff(self.now.astimezone(BEIJING))
            days = self.service.market.previous_trading_days(cutoff, dep.event_days)
            events = self.round_cache.limit_events.get(days)
            if events is None:
                events = self.service.market.limit_events(days, self.now, self.evidence.deadline)
                self.round_cache.limit_events[days] = events
            proof.add(events.stamp)
            if dep.needs_sealed:
                key = (sec, days)
                if key not in self.round_cache.closing_events:
                    self.round_cache.closing_events[key] = self.service.market.supplement_limit_events(
                        sec, events, self.now, self.evidence.deadline
                    )
                events = self.round_cache.closing_events[key]
                proof.add(events.stamp)
        boards = ()
        if dep.board_days:
            cutoff = closed_session_cutoff(self.now.astimezone(BEIJING))
            days = self.service.market.previous_trading_days(cutoff, dep.board_days)
            needed = tuple(day for day in days if day not in self.round_cache.boards)
            if needed:
                batch = self.service.market.dragon_boards(needed, self.now, self.evidence.deadline)
                if tuple(board.trading_date for board in batch) != needed:
                    raise Rejected(Problem("read_failed", "龙虎榜交易日不完整。"))
                self.round_cache.boards.update(zip(needed, batch, strict=True))
            boards = tuple(self.round_cache.boards[day] for day in days)
            for board in boards:
                proof.add(board.stamp)
        return FormulaInputs(sub, h, None, None, f, events, boards)

    def _fetch_quotes_batch(self, rows: Iterable[Member], current_fields: tuple[str, ...], formula_id: str) -> None:
        if not current_fields:
            return
        securities = tuple(
            dict.fromkeys(m.subject.security if isinstance(m.subject, PositionKey) else m.subject for m in rows)
        )
        if not securities:
            return
        need_field_set = frozenset(current_fields)
        missing = tuple(sec for sec in securities if self._lookup_quote(sec, need_field_set) is None)
        if not missing:
            return
        self.check()
        try:
            collected = self.service.market.quote_many(missing, self.evidence.deadline, fields=current_fields)
        except Rejected as exc:
            raise Rejected(replace(exc.problem, node_id=self.node_id, formula_id=formula_id)) from exc
        for sec, q_val in collected.items():
            self._store_quote(sec, need_field_set, q_val)

    def _attach_live_inputs(
        self, m: Member, base: FormulaInputs, dep: Dependencies, quote_fields: frozenset[str]
    ) -> FormulaInputs:
        self.check()
        sub = m.subject
        sec = sub.security if isinstance(sub, PositionKey) else sub
        proof = self.member_evidence[sub]
        q = p = None
        needs_return = "return_pct" in dep.position_fields
        if dep.current_fields or needs_return:
            value = self._lookup_quote(sec, quote_fields)
            assert value is not None
            if isinstance(value, Problem):
                raise Rejected(value)
            q = value
            live = needs_return or bool(set(dep.current_fields) & _LIVE_QUOTE_FIELDS)
            proof.add(q.stamp, self.ttl if live else None)
            if "main_net_inflow" in dep.current_fields and q.flow_stamp is not None:
                proof.add(q.flow_stamp, self.ttl)
        if dep.position_fields:
            pos_key = _position_subject(m)
            if pos_key is None:
                raise Rejected(
                    Problem(
                        "missing_input",
                        "当前证券缺少明确持仓归属，无法计算持仓字段",
                        node_id=self.node_id,
                        subject=sub,
                    )
                )
            p = self._get_context(
                pos_key,
                q.last if q and needs_return else None,
                "held_days" in dep.position_fields,
                proof,
            )
            if "holding_high" in dep.position_fields:
                p, peak_stamp = holding_peak(self.service.market, p, self.now, self.evidence.deadline)
                proof.add(peak_stamp, self.ttl)
        return replace(base, current=q, position=p)

    def resolved_member(self, member: Member) -> Member:
        """
        成员优先保留来源证券，仅在缺名时使用本轮已有的行情事实。
        """
        if member.security.name:
            return member
        for _, facts in self.round_cache.facts.get(member.security, ()):
            if isinstance(facts, SecurityFacts) and facts.security.name:
                return member.with_name(facts.security.name)
        return member

    def evaluate_leaf(
        self, rows: list[Member], snap: FormulaSnapshot, output: str | None = None
    ) -> dict[Subject, _LeafResult]:
        """
        仅对当前仍需判定该公式叶子（或单个命名输出）的成员按批次采集所需输入并求值。
        成员级输入或计算错误仅作为本叶子不可计算结果返回，不立即淘汰后续可短路的成员；公共失败立即上抛。

        :param rows: 尚未短路、需要评估该叶子的成员列表。
        :param snap: 所属公式快照。
        :param output: 指定单个命名输出；仅筛选公式为 None。
        :return: 主体到叶子求值结果的映射。
        """
        if not rows:
            return {}
        if output is None or (len(snap.use.outputs) == 1 and snap.use.outputs[0] == output):
            eval_snap = snap
        else:
            eval_snap = replace(snap, use=replace(snap.use, outputs=(output,)))

        dep_key = (snap.snapshot_id, output)
        if dep_key not in self.leaf_dependencies:
            self.leaf_dependencies[dep_key] = self._get_dependencies(eval_snap)
        dep = self.leaf_dependencies[dep_key]

        member_problems: dict[Subject, Problem] = {}
        fixed: dict[Subject, FormulaInputs] = {}

        self._fetch_facts_batch(rows, dep.fact_fields, snap.use.formula_id)
        for m in rows:
            try:
                fixed[m.subject] = self._acquire_static_inputs(m, dep, eval_snap.use.inputs)
            except Rejected as exc:
                member_problems[m.subject] = self._classify_input_error(snap, m, exc, output)

        current_fields = tuple(
            sorted(set(dep.current_fields) | ({"last"} if "return_pct" in dep.position_fields else set()))
        )
        need_field_set = frozenset(current_fields)
        self._fetch_quotes_batch(
            (m for m in rows if m.subject not in member_problems), current_fields, snap.use.formula_id
        )
        for m in rows:
            if m.subject in member_problems:
                continue
            try:
                fixed[m.subject] = self._attach_live_inputs(m, fixed[m.subject], dep, need_field_set)
            except Rejected as exc:
                member_problems[m.subject] = self._classify_input_error(snap, m, exc, output)

        outcomes: dict[Subject, _LeafResult] = {}
        for m in rows:
            sub = m.subject
            resolved = self.resolved_member(m)
            if sub in member_problems:
                outcomes[sub] = _LeafResult(resolved, problem=member_problems[sub])
                continue
            proof = self.member_evidence[sub]
            self._check_deadline(min(self.evidence.deadline, proof.deadline))
            i = fixed[sub]
            key = self._value_cache_key(eval_snap, output, sub, i)
            if key not in self.round_cache.values:
                try:
                    if output is None:
                        self.round_cache.values[key] = self.service.formulas.matches(eval_snap, i)
                    else:
                        computed_map = self.service.formulas.evaluate(eval_snap, i)
                        for out_name, out_val in computed_map.items():
                            out_key = self._value_cache_key(eval_snap, out_name, sub, i)
                            self.round_cache.values[out_key] = float(out_val)
                except Rejected as exc:
                    outcomes[sub] = _LeafResult(resolved, problem=self._classify_eval_error(snap, sub, exc, output))
                    continue
            cached = self.round_cache.values[key]
            if output is None:
                assert isinstance(cached, bool)
                outcomes[sub] = _LeafResult(resolved, value=cached)
            else:
                assert not isinstance(cached, bool)
                num = float(cached)
                next_outputs = m.outputs.copy()
                snap_outputs = dict(next_outputs.get(snap.snapshot_id, {}))
                snap_outputs[output] = num
                next_outputs[snap.snapshot_id] = snap_outputs
                outcomes[sub] = _LeafResult(replace(resolved, outputs=next_outputs), value=num)
        return outcomes

    def _check_deadline(self, deadline: datetime) -> None:
        self.check()
        if self.service.clock.now() >= deadline:
            raise Rejected(Problem("expired", "固定输入在计算前已过期"))

    def _acquire_static_batch_inputs(
        self, rows: list[Member], active: list[FormulaSnapshot], fixed: dict[tuple[str, Subject], FormulaInputs]
    ) -> None:
        for snap in active:
            dep = self.dependencies[snap.snapshot_id]
            pending = [m for m in rows if m.subject not in self.skipped]
            self._fetch_facts_batch(pending, dep.fact_fields, snap.use.formula_id)
            for m in pending:
                try:
                    fixed[snap.snapshot_id, m.subject] = self._acquire_static_inputs(m, dep, snap.use.inputs)
                except Rejected as exc:
                    self._reject_member(snap, m, exc)

    def _acquire_live_batch_inputs(
        self, rows: list[Member], active: list[FormulaSnapshot], fixed: dict[tuple[str, Subject], FormulaInputs]
    ) -> frozenset[str]:
        active_deps = [self.dependencies[snap.snapshot_id] for snap in active]
        current_fields = tuple(
            sorted(
                {field for dep in active_deps for field in dep.current_fields}
                | ({"last"} if any("return_pct" in dep.position_fields for dep in active_deps) else set())
            )
        )
        need_field_set = frozenset(current_fields)
        if current_fields:
            quote_snapshot = next(
                snap
                for snap in active
                if self.dependencies[snap.snapshot_id].current_fields
                or "return_pct" in self.dependencies[snap.snapshot_id].position_fields
            )
            self._fetch_quotes_batch(
                (m for m in rows if m.subject not in self.skipped), current_fields, quote_snapshot.use.formula_id
            )
        for snap in active:
            dep = self.dependencies[snap.snapshot_id]
            for m in rows:
                if m.subject in self.skipped:
                    continue
                try:
                    fixed[snap.snapshot_id, m.subject] = self._attach_live_inputs(
                        m, fixed[snap.snapshot_id, m.subject], dep, need_field_set
                    )
                except Rejected as exc:
                    self._reject_member(snap, m, exc)
        return need_field_set

    def run_snapshots(self, rows: list[Member], active: list[FormulaSnapshot]) -> list[Member]:
        """
        对当前待判成员按批次拉取所需输入并计算指定公式快照，返回未发生不可计算错误的更新后成员列表。
        """
        if not rows:
            return []
        if not active:
            return [self.resolved_member(m) for m in rows if m.subject not in self.skipped]

        for snap in active:
            if snap.snapshot_id not in self.dependencies:
                self.dependencies[snap.snapshot_id] = self._get_dependencies(snap)

        fixed: dict[tuple[str, Subject], FormulaInputs] = {}
        self._acquire_static_batch_inputs(rows, active, fixed)
        self._acquire_live_batch_inputs(rows, active, fixed)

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
                if not snap.use.outputs:
                    key = self._value_cache_key(snap, None, m.subject, i)
                    if key not in self.round_cache.values:
                        try:
                            self.round_cache.values[key] = self.service.formulas.matches(snap, i)
                        except Rejected as exc:
                            problem = self._classify_eval_error(snap, m.subject, exc)
                            self.skipped[m.subject] = replace(m, outputs=outputs, problem=problem)
                            break
                else:
                    out_keys = [
                        (out_name, self._value_cache_key(snap, out_name, m.subject, i)) for out_name in snap.use.outputs
                    ]
                    if any(k not in self.round_cache.values for _, k in out_keys):
                        try:
                            computed = self.service.formulas.evaluate(snap, i)
                        except Rejected as exc:
                            default_out = snap.use.outputs[0] if len(snap.use.outputs) == 1 else None
                            problem = self._classify_eval_error(snap, m.subject, exc, default_out)
                            self.skipped[m.subject] = replace(m, outputs=outputs, problem=problem)
                            break
                        for out_name, out_val in computed.items():
                            out_key = self._value_cache_key(snap, out_name, m.subject, i)
                            self.round_cache.values[out_key] = float(out_val)
                    outputs[snap.snapshot_id] = {
                        out_name: float(self.round_cache.values[k]) for out_name, k in out_keys
                    }
            if m.subject not in self.skipped:
                result.append(replace(self.resolved_member(m), outputs=outputs))
        return result

    def finalize_evidence(self, valid_subjects: Iterable[Subject]) -> None:
        """
        仅将最终有效计算成员的输入依据并入节点证据，避免不可计算成员的旧报价误缩短有效成员期限。
        """
        for sub in valid_subjects:
            proof = self.member_evidence[sub]
            self.evidence.merge(proof)
        self._check_deadline(self.evidence.deadline)


@dataclass(frozen=True)
class _OperandResult:
    member: Member
    value: float | None = None
    problem: Problem | None = None
    data_backed: bool = False


@dataclass(frozen=True)
class _ComparisonOutcome:
    member: Member
    status: ConditionStatus
    measurement: ComparisonMeasurement
    problem: Problem | None = None
    data_backed: bool = False


def _evaluate_field_operand(
    op: FieldOperand,
    members: list[Member],
    evaluator: _BatchEvaluator,
    *,
    rank_data_backed: bool,
) -> dict[Subject, _OperandResult]:
    out: dict[Subject, _OperandResult] = {}
    if op.namespace == "source":
        for m in members:
            updated = evaluator.resolved_member(m)
            val = m.strategy_hit_count
            if val is None:
                prob = Problem(
                    "missing_input",
                    "缺少完整来源策略快照，无法计算来源策略命中数",
                    node_id=evaluator.node_id,
                    subject=m.subject,
                    field=op.field,
                )
                out[m.subject] = _OperandResult(updated, problem=prob, data_backed=False)
            else:
                out[m.subject] = _OperandResult(updated, value=float(val), data_backed=True)
        return out

    if op.namespace == "sort":
        for m in members:
            updated = evaluator.resolved_member(m)
            val = m.rank if op.field == "rank" else m.score
            if val is None:
                prob = Problem(
                    "missing_input", "缺少排序依据", node_id=evaluator.node_id, subject=m.subject, field=op.field
                )
                out[m.subject] = _OperandResult(updated, problem=prob, data_backed=False)
            else:
                out[m.subject] = _OperandResult(updated, value=float(val), data_backed=rank_data_backed)
        return out

    if op.namespace == "market":
        need_fields = (op.field,)
        evaluator._fetch_quotes_batch(members, need_fields, f"field:market.{op.field}")
        need_set = frozenset(need_fields)
        for m in members:
            updated = evaluator.resolved_member(m)
            sec = m.security
            proof = evaluator.member_evidence[m.subject]
            q_val = evaluator._lookup_quote(sec, need_set)
            assert q_val is not None
            if isinstance(q_val, Problem):
                out[m.subject] = _OperandResult(
                    updated,
                    problem=replace(q_val, node_id=evaluator.node_id, subject=m.subject, field=op.field),
                    data_backed=False,
                )
                continue
            if op.field == "main_net_inflow" and (
                q_val.flow_stamp is None or q_val.flow_stamp.trading_date != q_val.stamp.trading_date
            ):
                prob = next((p for p in q_val.problems if p.field == op.field), None) or Problem(
                    "missing_input",
                    "缺少当日主力净流入依据",
                    node_id=evaluator.node_id,
                    subject=m.subject,
                    field=op.field,
                )
                out[m.subject] = _OperandResult(updated, problem=prob, data_backed=False)
                continue
            raw = getattr(q_val, op.field, None)
            if raw is None or not isfinite(float(raw)):
                prob = next((p for p in q_val.problems if p.field == op.field), None) or Problem(
                    "missing_input",
                    f"行情字段 {op.field} 缺失",
                    node_id=evaluator.node_id,
                    subject=m.subject,
                    field=op.field,
                )
                out[m.subject] = _OperandResult(
                    updated,
                    problem=replace(prob, node_id=evaluator.node_id, subject=m.subject, field=op.field),
                    data_backed=False,
                )
                continue
            live = op.field in _LIVE_QUOTE_FIELDS or op.field == "main_net_inflow"
            proof.add(q_val.stamp, evaluator.ttl if live else None)
            if op.field == "main_net_inflow" and q_val.flow_stamp is not None:
                proof.add(q_val.flow_stamp, evaluator.ttl)
            numeric = float(raw / 100) if op.field == "change_pct" else float(raw)
            out[m.subject] = _OperandResult(updated, value=numeric, data_backed=True)
        return out

    assert op.namespace == "position"
    if op.field == "return_pct":
        evaluator._fetch_quotes_batch(members, ("last",), "field:position.return_pct")
    last_need = frozenset({"last"})
    for m in members:
        updated = evaluator.resolved_member(m)
        sec = m.security
        proof = evaluator.member_evidence[m.subject]
        if op.unit_scope == "fixed":
            target_uid = op.unit_id
        else:
            pos_key = _position_subject(m)
            target_uid = pos_key.unit_id if pos_key is not None else None
        if not target_uid:
            prob = Problem(
                "missing_input",
                "当前证券缺少明确交易单元归属，无法计算持仓字段",
                node_id=evaluator.node_id,
                subject=m.subject,
                field=op.field,
            )
            out[m.subject] = _OperandResult(updated, problem=prob, data_backed=False)
            continue
        unit_positions = evaluator._get_unit_positions(target_uid, proof)
        pos = unit_positions.get(sec)
        if op.field == "shares":
            out[m.subject] = _OperandResult(
                updated, value=float(pos.shares if pos is not None else 0), data_backed=True
            )
            continue
        if op.field == "sellable_shares":
            out[m.subject] = _OperandResult(
                updated, value=float(pos.sellable_shares if pos is not None else 0), data_backed=True
            )
            continue
        if pos is None:
            prob = Problem(
                "missing_input",
                f"交易单元 {target_uid} 当前空仓，{op.field} 不可计算",
                node_id=evaluator.node_id,
                subject=m.subject,
                field=op.field,
            )
            out[m.subject] = _OperandResult(updated, problem=prob, data_backed=False)
            continue
        if op.field == "cost_price":
            out[m.subject] = _OperandResult(updated, value=float(pos.cost_price), data_backed=True)
            continue
        pos_key = PositionKey(target_uid, sec)
        if op.field == "return_pct":
            q_val = evaluator._lookup_quote(sec, last_need)
            assert q_val is not None
            if isinstance(q_val, Problem):
                out[m.subject] = _OperandResult(
                    updated,
                    problem=replace(q_val, node_id=evaluator.node_id, subject=m.subject, field=op.field),
                    data_backed=False,
                )
                continue
            if q_val.last is None or not q_val.last.is_finite() or q_val.last <= 0 or pos.cost_price <= 0:
                prob = Problem(
                    "missing_input",
                    "缺少有效最新价，无法计算持仓收益率",
                    node_id=evaluator.node_id,
                    subject=m.subject,
                    field=op.field,
                )
                out[m.subject] = _OperandResult(updated, problem=prob, data_backed=False)
                continue
            proof.add(q_val.stamp, evaluator.ttl)
            out[m.subject] = _OperandResult(updated, value=float(q_val.last / pos.cost_price - 1), data_backed=True)
            continue
        try:
            ctx = evaluator._get_context(pos_key, None, op.field == "held_days", proof)
            if op.field == "holding_high":
                ctx, peak_stamp = holding_peak(
                    evaluator.service.market, ctx, evaluator.now, evaluator.evidence.deadline
                )
                proof.add(peak_stamp, evaluator.ttl)
                val = ctx.holding_high
            else:
                val = ctx.held_days
        except Rejected as exc:
            if exc.problem.code in _MEMBER_EVAL_ERROR_CODES or exc.problem.code == "expired":
                out[m.subject] = _OperandResult(
                    updated,
                    problem=replace(exc.problem, node_id=evaluator.node_id, subject=m.subject, field=op.field),
                    data_backed=False,
                )
                continue
            raise Rejected(replace(exc.problem, node_id=evaluator.node_id)) from exc
        if val is None or not isfinite(float(val)):
            prob = Problem(
                "missing_input",
                f"持仓字段 {op.field} 不可计算",
                node_id=evaluator.node_id,
                subject=m.subject,
                field=op.field,
            )
            out[m.subject] = _OperandResult(updated, problem=prob, data_backed=False)
        else:
            out[m.subject] = _OperandResult(updated, value=float(val), data_backed=True)
    return out


def _evaluate_operand(
    op: NumericOperand,
    members: list[Member],
    evaluator: _BatchEvaluator,
    snapshots: dict[str, FormulaSnapshot],
    *,
    rank_data_backed: bool,
) -> dict[Subject, _OperandResult]:
    if not members:
        return {}
    if isinstance(op, ConstantOperand):
        return {
            m.subject: _OperandResult(
                evaluator.resolved_member(m),
                value=float(op.value),
                data_backed=False,
            )
            for m in members
        }
    if isinstance(op, FieldOperand):
        return _evaluate_field_operand(op, members, evaluator, rank_data_backed=rank_data_backed)
    if isinstance(op, ScalarOperand):
        out: dict[Subject, _OperandResult] = {}
        for m in members:
            updated = evaluator.resolved_member(m)
            if op.value == "strategy_hit_count":
                val = m.strategy_hit_count
                if val is None:
                    prob = Problem(
                        "missing_input",
                        "缺少完整来源策略快照，无法计算来源策略命中数",
                        node_id=evaluator.node_id,
                        subject=m.subject,
                    )
                    out[m.subject] = _OperandResult(updated, problem=prob, data_backed=False)
                else:
                    out[m.subject] = _OperandResult(updated, value=float(val), data_backed=True)
                continue
            val = m.rank if op.value == "rank" else m.score
            if val is None:
                prob = Problem("missing_input", "缺少排序依据", node_id=evaluator.node_id, subject=m.subject)
                out[m.subject] = _OperandResult(updated, problem=prob, data_backed=False)
            else:
                out[m.subject] = _OperandResult(updated, value=float(val), data_backed=rank_data_backed)
        return out
    assert isinstance(op, FormulaOperand)
    snap = snapshots[dump(op.use)]
    leaf_map = evaluator.evaluate_leaf(members, snap, op.output)
    dep = evaluator.leaf_dependencies.get((snap.snapshot_id, op.output))
    real = not (isinstance(dep, Dependencies) and dep.constant_only)
    out = {}
    for m in members:
        res = leaf_map[m.subject]
        if res.problem is not None:
            out[m.subject] = _OperandResult(res.member, problem=res.problem, data_backed=False)
        else:
            assert isinstance(res.value, (int, float)) and not isinstance(res.value, bool)
            out[m.subject] = _OperandResult(res.member, value=float(res.value), data_backed=real)
    return out


def _evaluate_comparison(
    subjects: list[Subject],
    left_map: dict[Subject, _OperandResult],
    comparison: Comparison,
    evaluator: _BatchEvaluator,
    snapshots: dict[str, FormulaSnapshot],
    *,
    rank_data_backed: bool,
) -> dict[Subject, _ComparisonOutcome]:
    current_member = {sub: left_map[sub].member for sub in subjects}
    const_right = float(comparison.threshold.value) if isinstance(comparison.threshold, ConstantOperand) else None
    const_upper = (
        float(comparison.upper.value)
        if comparison.operator == "between" and isinstance(comparison.upper, ConstantOperand)
        else None
    )

    ok_left = [sub for sub in subjects if left_map[sub].problem is None and left_map[sub].value is not None]
    right_map = _evaluate_operand(
        comparison.threshold,
        [current_member[sub] for sub in ok_left],
        evaluator,
        snapshots,
        rank_data_backed=rank_data_backed,
    )
    for sub, res in right_map.items():
        current_member[sub] = res.member

    upper_map: dict[Subject, _OperandResult] = {}
    if comparison.operator == "between" and comparison.upper is not None:
        ok_right = [sub for sub in ok_left if right_map[sub].problem is None and right_map[sub].value is not None]
        upper_map = _evaluate_operand(
            comparison.upper,
            [current_member[sub] for sub in ok_right],
            evaluator,
            snapshots,
            rank_data_backed=rank_data_backed,
        )
        for sub, res in upper_map.items():
            current_member[sub] = res.member

    outcomes: dict[Subject, _ComparisonOutcome] = {}
    for sub in subjects:
        left_res = left_map[sub]
        if left_res.problem is not None or left_res.value is None:
            prob = left_res.problem or Problem(
                "missing_input", "缺少左侧比较值", node_id=evaluator.node_id, subject=sub
            )
            outcomes[sub] = _ComparisonOutcome(
                current_member[sub],
                "not_computable",
                ComparisonMeasurement(left_value=None, right_value=const_right, upper_value=const_upper),
                problem=prob,
                data_backed=False,
            )
            continue
        right_res = right_map[sub]
        if right_res.problem is not None or right_res.value is None:
            prob = right_res.problem or Problem(
                "missing_input", "缺少右侧比较值", node_id=evaluator.node_id, subject=sub
            )
            outcomes[sub] = _ComparisonOutcome(
                current_member[sub],
                "not_computable",
                ComparisonMeasurement(left_value=left_res.value, right_value=None, upper_value=const_upper),
                problem=prob,
                data_backed=False,
            )
            continue
        upper_val: float | None = None
        upper_real = False
        if comparison.operator == "between":
            if comparison.upper is None:
                prob = Problem("invalid", "闭区间缺少上限操作数", node_id=evaluator.node_id, subject=sub)
                outcomes[sub] = _ComparisonOutcome(
                    current_member[sub],
                    "not_computable",
                    ComparisonMeasurement(left_value=left_res.value, right_value=right_res.value, upper_value=None),
                    problem=prob,
                    data_backed=False,
                )
                continue
            upper_res = upper_map[sub]
            if upper_res.problem is not None or upper_res.value is None:
                prob = upper_res.problem or Problem(
                    "missing_input", "缺少闭区间上限值", node_id=evaluator.node_id, subject=sub
                )
                outcomes[sub] = _ComparisonOutcome(
                    current_member[sub],
                    "not_computable",
                    ComparisonMeasurement(left_value=left_res.value, right_value=right_res.value, upper_value=None),
                    problem=prob,
                    data_backed=False,
                )
                continue
            upper_val = upper_res.value
            upper_real = upper_res.data_backed

        matched = compare_value(comparison.operator, left_res.value, right_res.value, upper_val)
        outcomes[sub] = _ComparisonOutcome(
            current_member[sub],
            "matched" if matched else "not_matched",
            ComparisonMeasurement(left_value=left_res.value, right_value=right_res.value, upper_value=upper_val),
            problem=None,
            data_backed=left_res.data_backed or right_res.data_backed or upper_real,
        )
    return outcomes


def _eval_condition_node(
    node: ConditionNode,
    members: list[Member],
    evaluator: _BatchEvaluator,
    snapshots: dict[str, FormulaSnapshot],
    *,
    rank_data_backed: bool,
) -> dict[Subject, _EvalOutcome]:
    if not members:
        return {}
    if isinstance(node, CompareCondition):
        subjects = [m.subject for m in members]
        left_map = _evaluate_operand(node.left, members, evaluator, snapshots, rank_data_backed=rank_data_backed)
        cmp_map = _evaluate_comparison(
            subjects, left_map, node.comparison, evaluator, snapshots, rank_data_backed=rank_data_backed
        )
        return {
            sub: _EvalOutcome(
                cmp_map[sub].member,
                ConditionEvaluation(
                    kind="compare",
                    status=cmp_map[sub].status,
                    problem=cmp_map[sub].problem,
                    measurement=cmp_map[sub].measurement,
                ),
                data_backed=cmp_map[sub].data_backed,
            )
            for sub in subjects
        }

    if isinstance(node, FormulaCondition):
        snap = snapshots[dump(node.use)]
        if not node.use.outputs:
            leaf_map = evaluator.evaluate_leaf(members, snap, None)
            dep = evaluator.leaf_dependencies.get((snap.snapshot_id, None))
            leaf_real = not (isinstance(dep, Dependencies) and dep.constant_only)
            outcomes: dict[Subject, _EvalOutcome] = {}
            for m in members:
                res = leaf_map[m.subject]
                if res.problem is not None:
                    ev = ConditionEvaluation("formula", "not_computable", combine=node.combine, problem=res.problem)
                    outcomes[m.subject] = _EvalOutcome(res.member, ev, data_backed=False)
                else:
                    assert isinstance(res.value, bool)
                    ev = ConditionEvaluation("formula", "matched" if res.value else "not_matched", combine=node.combine)
                    outcomes[m.subject] = _EvalOutcome(res.member, ev, data_backed=leaf_real)
            return outcomes

        active_subjects = [m.subject for m in members]
        current_member = {m.subject: m for m in members}
        out_statuses: dict[Subject, dict[str, ConditionStatus]] = {m.subject: {} for m in members}
        out_measurements: dict[Subject, dict[str, ComparisonMeasurement]] = {m.subject: {} for m in members}
        out_problems: dict[Subject, dict[str, Problem]] = {m.subject: {} for m in members}
        decided: dict[Subject, ConditionStatus] = {}
        matched_real: set[Subject] = set()
        not_matched_real: set[Subject] = set()

        for out_name in node.use.outputs:
            active_set = set(active_subjects)
            for m in members:
                if m.subject not in active_set:
                    out_statuses[m.subject][out_name] = "not_evaluated"
            if not active_subjects:
                continue
            leaf_map = evaluator.evaluate_leaf([current_member[s] for s in active_subjects], snap, out_name)
            dep = evaluator.leaf_dependencies.get((snap.snapshot_id, out_name))
            out_real = not (isinstance(dep, Dependencies) and dep.constant_only)
            left_map = {
                sub: _OperandResult(
                    leaf_map[sub].member,
                    value=None if leaf_map[sub].problem is not None else float(cast(float, leaf_map[sub].value)),
                    problem=leaf_map[sub].problem,
                    data_backed=out_real if leaf_map[sub].problem is None else False,
                )
                for sub in active_subjects
            }
            cmp_map = _evaluate_comparison(
                active_subjects,
                left_map,
                node.comparisons[out_name],
                evaluator,
                snapshots,
                rank_data_backed=rank_data_backed,
            )
            next_active: list[Subject] = []
            for sub in active_subjects:
                cmp_res = cmp_map[sub]
                current_member[sub] = cmp_res.member
                out_statuses[sub][out_name] = cmp_res.status
                out_measurements[sub][out_name] = cmp_res.measurement
                if cmp_res.status == "not_computable":
                    assert cmp_res.problem is not None
                    out_problems[sub][out_name] = cmp_res.problem
                    next_active.append(sub)
                    continue
                if cmp_res.data_backed:
                    if cmp_res.status == "matched":
                        matched_real.add(sub)
                    else:
                        not_matched_real.add(sub)
                if node.combine == "all" and cmp_res.status == "not_matched":
                    decided[sub] = "not_matched"
                elif node.combine == "any" and cmp_res.status == "matched":
                    decided[sub] = "matched"
                else:
                    next_active.append(sub)
            active_subjects = next_active

        outcomes = {}
        for m in members:
            sub = m.subject
            if sub in decided:
                status = decided[sub]
                prob = None
            elif out_problems[sub]:
                status = "not_computable"
                prob = next(iter(out_problems[sub].values()))
            else:
                status = "matched" if node.combine == "all" else "not_matched"
                prob = None
            is_backed = (
                sub in matched_real
                if status == "matched"
                else sub in not_matched_real
                if status == "not_matched"
                else False
            )
            outcomes[sub] = _EvalOutcome(
                current_member[sub],
                ConditionEvaluation(
                    kind="formula",
                    status=status,
                    combine=node.combine,
                    outputs=out_statuses[sub],
                    problem=prob,
                    output_measurements=out_measurements[sub],
                    output_problems=out_problems[sub],
                ),
                data_backed=is_backed,
            )
        return outcomes

    assert isinstance(node, ConditionGroup)
    active_subjects = [m.subject for m in members]
    current_member = {m.subject: m for m in members}
    child_evals: dict[Subject, list[ConditionEvaluation]] = {m.subject: [] for m in members}
    unknown_problem = {}
    group_decided: dict[Subject, ConditionStatus] = {}
    group_matched_real: set[Subject] = set()
    group_not_matched_real: set[Subject] = set()

    for child in node.items:
        active_set = set(active_subjects)
        for m in members:
            if m.subject not in active_set:
                child_evals[m.subject].append(not_evaluated_tree(child))
        if not active_subjects:
            continue
        child_outcomes = _eval_condition_node(
            child,
            [current_member[s] for s in active_subjects],
            evaluator,
            snapshots,
            rank_data_backed=rank_data_backed,
        )
        next_active = []
        for sub in active_subjects:
            out = child_outcomes[sub]
            current_member[sub] = out.member
            child_evals[sub].append(out.evaluation)
            if out.evaluation.status == "not_computable":
                if out.evaluation.problem is not None:
                    unknown_problem.setdefault(sub, out.evaluation.problem)
                next_active.append(sub)
            elif out.evaluation.status == "matched":
                if out.data_backed:
                    group_matched_real.add(sub)
                if node.combine == "any":
                    group_decided[sub] = "matched"
                else:
                    next_active.append(sub)
            else:
                if out.data_backed:
                    group_not_matched_real.add(sub)
                if node.combine == "all":
                    group_decided[sub] = "not_matched"
                else:
                    next_active.append(sub)
        active_subjects = next_active

    outcomes = {}
    for m in members:
        sub = m.subject
        status: ConditionStatus
        if sub in group_decided:
            status = group_decided[sub]
            prob = None
        elif sub in unknown_problem:
            status = "not_computable"
            prob = unknown_problem[sub]
        else:
            status = "matched" if node.combine == "all" else "not_matched"
            prob = None
        is_backed = (
            sub in group_matched_real
            if status == "matched"
            else sub in group_not_matched_real
            if status == "not_matched"
            else False
        )
        outcomes[sub] = _EvalOutcome(
            current_member[sub],
            ConditionEvaluation(
                kind="group",
                status=status,
                combine=node.combine,
                items=tuple(child_evals[sub]),
                problem=prob,
            ),
            data_backed=is_backed,
        )
    return outcomes


def calculate_route(
    service: WorkflowCommands,
    node_id: str,
    config: RouteNode,
    rows: tuple[Member, ...],
    snapshots: dict[str, FormulaSnapshot],
    cache: RoundCache,
    evidence: Evidence,
    ttl: int,
    check: Callable[[], None],
    *,
    rank_data_backed: bool = True,
) -> RouteCalculation:
    """
    按所选匹配模式对每个成员执行嵌套条件组的 Kleene 三值判断与短路求值：
    互斥匹配在命中或不可计算时停止，独立匹配保留每路的归属、不可计算原因和替代判断资格。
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
    :return: 各出口的确定和未知归属，以及本节点与上游的不可计算清单。
    """
    uses_current_pos = _route_uses_position_fields(service, config, snapshots)
    per_unit = bool(config.unit_ids) or (
        uses_current_pos
        and any(
            m.problem is None
            and (
                len(m.unit_ids) > 1
                or len(m.holdings) > 1
                or (len(m.unit_ids) == 1 and not isinstance(m.subject, PositionKey))
            )
            for m in rows
        )
    )
    eval_rows: tuple[Member, ...]
    if per_unit:
        expanded: list[Member] = []
        for m in rows:
            if m.problem is not None:
                expanded.append(m)
                continue
            if config.unit_ids:
                target_units = config.unit_ids
            else:
                target_units = (
                    m.unit_ids
                    or tuple(h.unit_id for h in m.holdings)
                    or ((m.subject.unit_id,) if isinstance(m.subject, PositionKey) else ())
                )
            if target_units:
                by_uid = {h.unit_id: h for h in m.holdings}
                for uid in target_units:
                    holding = by_uid.get(uid)
                    expanded.append(
                        replace(
                            m,
                            subject=PositionKey(uid, m.security),
                            unit_ids=(uid,),
                            holdings=(holding,) if holding is not None else (),
                            shares=holding.shares if holding is not None else None,
                        )
                    )
            else:
                expanded.append(m)
        eval_rows = tuple(expanded)
    else:
        eval_rows = rows

    evaluator = _BatchEvaluator(service, node_id, eval_rows, cache, evidence, ttl, check)
    upstream_skipped = dict(evaluator.skipped)
    undecided = [m for m in eval_rows if m.subject not in upstream_skipped]
    decisions = {member.subject: _RouteDecision(member) for member in undecided}
    independent = config.match_mode == "independent"
    evaluation_order = {rule.port_id: index for index, rule in enumerate(config.rules)}
    rules = sorted(config.rules, key=lambda rule: rule.port_id) if independent else config.rules

    for rule in rules:
        if independent:
            evaluator.member_evidence = {
                member.subject: Evidence(evidence.deadline, deadline_reason=evidence.deadline_reason)
                for member in undecided
            }
        if not independent:
            for decision in decisions.values():
                if decision.matched_data_backed or decision.unknowns:
                    decision.evaluations.append(
                        RuleEvaluation(rule.port_id, "not_evaluated", not_evaluated_tree(rule.condition))
                    )
        if not undecided:
            continue
        outcomes = _eval_condition_node(
            rule.condition, undecided, evaluator, snapshots, rank_data_backed=rank_data_backed
        )
        next_undecided: list[Member] = []
        for m in undecided:
            sub = m.subject
            out = outcomes[sub]
            decision = decisions[sub]
            decision.member = out.member
            decision.evaluations.append(RuleEvaluation(rule.port_id, out.evaluation.status, out.evaluation))
            if out.evaluation.status == "matched":
                decision.matched_data_backed[rule.port_id] = out.data_backed
            elif out.evaluation.status == "not_computable":
                decision.unknowns[rule.port_id] = out.evaluation.problem or Problem(
                    "missing_input", "条件不可计算", node_id=node_id, subject=sub
                )
            elif out.data_backed:
                decision.fallback_data_backed = True
            if independent and out.evaluation.status in ("matched", "not_matched"):
                proof = evaluator.member_evidence[sub]
                if out.evaluation.status == "matched":
                    decision.matched_evidence = _merge_route_evidence(decision.matched_evidence, proof)
                else:
                    decision.fallback_evidence = _merge_route_evidence(decision.fallback_evidence, proof)
            if independent or out.evaluation.status == "not_matched":
                next_undecided.append(out.member)
        undecided = next_undecided

    raw_decisions: dict[Subject, RawRouteDecision] = {}
    routed: dict[str, list[Member]] = {rule.port_id: [] for rule in config.rules}
    routed[ROUTE_OTHER_PORT_ID] = []
    skipped_list: list[Member] = []
    incomputable_list: list[Member] = []
    skipped_by_port: dict[str, list[Member]] = {port_id: [] if independent else skipped_list for port_id in routed}
    for m in eval_rows:
        sub = m.subject
        if sub in upstream_skipped:
            skipped_list.append(upstream_skipped[sub])
            if independent:
                for skipped in skipped_by_port.values():
                    skipped.append(m)
            continue
        decision = decisions[sub]
        if independent:
            decision.evaluations.sort(key=lambda evaluation: evaluation_order[evaluation.port_id])
        resolved = evaluator.resolved_member(decision.member)
        raw_decisions[sub] = RawRouteDecision(
            member=resolved,
            evaluations=tuple(decision.evaluations),
            matched_data_backed=dict(decision.matched_data_backed),
            unknowns=dict(decision.unknowns),
            fallback_data_backed=decision.fallback_data_backed,
        )
        cur = replace(resolved, evaluations=tuple(decision.evaluations))
        if decision.unknowns:
            final_m = replace(
                cur,
                problem=next(iter(decision.unknowns.values())),
                matched_port_id=ROUTE_INCOMPUTABLE_PORT_ID,
                stop_reason=None if independent else "incomputable",
            )
            skipped_list.append(final_m)
            incomputable_list.append(final_m)
            if independent:
                for port_id, problem in decision.unknowns.items():
                    skipped_by_port[port_id].append(replace(final_m, problem=problem))
                if not decision.matched_data_backed:
                    skipped_by_port[ROUTE_OTHER_PORT_ID].append(final_m)
        elif not decision.matched_data_backed:
            decision.matched_data_backed[ROUTE_OTHER_PORT_ID] = decision.fallback_data_backed
        for port_id, data_backed in decision.matched_data_backed.items():
            routed[port_id].append(
                replace(
                    cur,
                    trade_restricted=cur.trade_restricted and not data_backed,
                    matched_port_id=port_id,
                    stop_reason=None
                    if independent
                    else "fallback_other"
                    if port_id == ROUTE_OTHER_PORT_ID
                    else "matched_rule",
                )
            )

    if independent:
        evaluator.member_evidence = {
            sub: proof
            for sub, decision in decisions.items()
            if decision.matched_data_backed
            and (proof := decision.matched_evidence or decision.fallback_evidence) is not None
        }
    evaluator.finalize_evidence(sub for sub, decision in decisions.items() if decision.matched_data_backed)
    gating_input = RouteGatingInput(
        eval_rows=eval_rows,
        decisions=raw_decisions,
        upstream_skipped=upstream_skipped,
        per_unit=per_unit,
    )
    if per_unit:
        return RouteCalculation(
            by_port={port_id: _collapse_by_security(members) for port_id, members in routed.items()},
            skipped=_collapse_by_security(skipped_list),
            incomputable=_collapse_by_security(incomputable_list),
            upstream_skipped=_collapse_by_security(upstream_skipped.values()),
            skipped_by_port={port_id: _collapse_by_security(items) for port_id, items in skipped_by_port.items()},
            gating=gating_input,
        )
    return RouteCalculation(
        by_port={port_id: tuple(members) for port_id, members in routed.items()},
        skipped=tuple(skipped_list),
        incomputable=tuple(incomputable_list),
        upstream_skipped=tuple(upstream_skipped.values()),
        skipped_by_port={port_id: tuple(items) for port_id, items in skipped_by_port.items()},
        gating=gating_input,
    )


def calculate(
    service: WorkflowCommands,
    node_id: str,
    config: SortNode,
    rows: tuple[Member, ...],
    snapshots: dict[str, FormulaSnapshot],
    cache: RoundCache,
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
