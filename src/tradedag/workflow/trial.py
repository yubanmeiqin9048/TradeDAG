from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Literal

from tradedag_sdk.data import Stamp
from tradedag_sdk.types import BEIJING, Clock, PositionKey, Problem, Rejected, Security, Subject, is_market_reference

from tradedag.advice import AdviceResult, AdviceRouter, AdviceService, EphemeralAdviceProgress
from tradedag.formula import (
    Definition,
    ExpressionValue,
    FieldRefValue,
    FormulaOutputValue,
    FormulaService,
    FormulaSnapshot,
    FormulaUse,
    PositionContext,
    ValueSpec,
    compile_expression,
    iter_value_spec_uses,
    resolve_etf_quote,
    select,
    validate_definition,
)
from tradedag.kernel import UnitOfWork
from tradedag.market import MarketData
from tradedag.sources import EphemeralPublications, Sources
from tradedag.trading.models import Execution, FillRecord, Ledger, OpenOrderSnapshot, Position, Unit
from tradedag.watchlist import WatchlistService

from .collections import combine, order_key
from .environments.live import pin_providers
from .fields import BUILTIN_EXPRESSION_FIELD_MAP, DEFAULT_EXPRESSION_INPUT_SPEC, MARKET_FIELDS_BY_NAME
from .graph import dump, uses
from .models import (
    ComputeNode,
    Graph,
    Member,
    MemberHolding,
    PositionsNode,
    RouteNode,
    SecuritiesNode,
    SetNode,
    SortNode,
    SourceNode,
    TakeNode,
    WatchlistNode,
)
from .nodes import (
    AdvicePending,
    BatchEvaluator,
    Evidence,
    RoundCache,
    calculate_compute,
    calculate_route,
    calculate_sort,
    evaluate_operand,
    resolve_dynamic_params,
)
from .service import WorkflowService


@dataclass(frozen=True)
class TrialItemResult:
    """
    单个对象（证券或持仓）的批量试算明细。
    """

    subject: Subject
    security_name: str | None
    status: Literal["ok", "matched", "not_matched", "not_computable"]
    inputs: dict[str, float | None]
    outputs: dict[str, float]
    matched: bool | None
    problem: Problem | None


@dataclass(frozen=True)
class BatchTrialOutcome:
    """
    一次只读批量试算的汇总结果与采集依据。
    """

    evaluated_at: datetime
    reference_security: Security | None
    items: tuple[TrialItemResult, ...]
    stamps: tuple[Stamp, ...]


class _TrialEvalEnv:
    def __init__(
        self,
        *,
        uow: UnitOfWork,
        clock: Clock,
        formulas: FormulaService,
        market: MarketData,
        ledger: Ledger,
        execution: Execution | None = None,
        sources: Sources | None = None,
        watchlists: WatchlistService | None = None,
        advice: AdviceService | AdviceRouter | None = None,
    ) -> None:
        self._uow = uow
        self.clock = clock
        self.formulas = formulas
        self.market = market
        self._ledger = ledger
        self._execution = execution
        self.sources = sources
        self.watchlists = watchlists
        self.advice = advice
        self._advice_progress = EphemeralAdviceProgress()

    def read_position_context(
        self, pos_key: PositionKey, day: date, last: Decimal | None, *, need_held_days: bool
    ) -> PositionContext:
        with self._uow.read() as tx:
            return self._ledger.context(tx, pos_key, day, last, need_held_days=need_held_days)

    def read_unit_positions(self, unit_id: str, *, as_of: date | None = None) -> tuple[Position, ...]:
        with self._uow.read() as tx:
            return self._ledger.positions(tx, (unit_id,))

    def read_unit(self, unit_id: str) -> Unit | None:
        with self._uow.read() as tx:
            found = self._ledger.units(tx, (unit_id,))
            return found[0] if found else None

    def read_unit_day_start(self, unit_id: str, *, as_of: date) -> dict[PositionKey, int]:
        with self._uow.read() as tx:
            return self._ledger.day_start_positions(tx, (unit_id,), as_of=as_of)

    def read_unit_trade_fills(self, unit: Unit) -> tuple[FillRecord, ...]:
        if self._execution is None:
            return ()
        with self._uow.read() as tx:
            fee_reader = getattr(self._ledger, "fill_fees_in_tx", None)
            fee_by_fill = fee_reader(tx) if callable(fee_reader) else {}
            list_fills = getattr(self._execution, "list_fill_records_in_tx", None)
            if callable(list_fills):
                return tuple(
                    list_fills(
                        tx,
                        fee_by_fill=fee_by_fill,
                        environment=unit.environment,
                        unit_id=unit.unit_id,
                        cycle_id=unit.cycle_id,
                    )
                )
            return ()

    def read_unit_open_orders(self, unit: Unit) -> tuple[OpenOrderSnapshot, ...]:
        if self._execution is None:
            return ()
        with self._uow.read() as tx:
            return self._execution.open_orders_in_tx(
                tx,
                unit_ids=(unit.unit_id,),
                active_cycles={unit.unit_id: unit.cycle_id},
            )

    def read_position_advice(self, day: date, deadline: datetime) -> AdviceResult:
        if self.advice is None:
            raise Rejected(Problem("missing_input", "未选用仓位建议插件"))
        return self.advice.read_ephemeral(day, deadline, self._advice_progress)


def _resolve_uow(formulas: FormulaService, workflows: WorkflowService | None, uow: UnitOfWork | None) -> UnitOfWork:
    if uow is not None:
        return uow
    if workflows is not None:
        return workflows.uow
    candidate = getattr(formulas, "uow", None) or getattr(formulas, "_uow", None)
    if candidate is None:
        raise Rejected(Problem("unsupported", "试算环境缺少只读事务入口"))
    return candidate


def _build_ephemeral_snapshots(
    formulas: FormulaService,
    formula_uses: tuple[FormulaUse, ...],
    *,
    override_def: Definition | None = None,
) -> dict[str, FormulaSnapshot]:
    snapshots: dict[str, FormulaSnapshot] = {}
    for use in formula_uses:
        key = dump(use)
        if key in snapshots:
            continue
        if override_def is not None and override_def.formula_id == use.formula_id:
            definition = override_def
        else:
            definition = formulas.get_formula(use.formula_id)
        snapshots[key] = FormulaSnapshot(f"trial-{len(snapshots)}", "trial", definition, use)
    return snapshots


def _holding_member(ledger: Ledger, uow: UnitOfWork, position: PositionKey) -> Member:
    with uow.read() as tx:
        holdings = [
            MemberHolding(pos.position.unit_id, pos.shares, pos.sellable_shares, pos.cost_price)
            for pos in ledger.positions(tx, (position.unit_id,))
            if pos.position == position
        ]
    shares = holdings[0].shares if holdings else None
    return Member(position, (), {}, (), None, None, None, shares, holdings=tuple(holdings))


def _upstream_ancestors(target_node_id: str, incoming: dict[str, list[tuple[str, str, str]]]) -> set[str]:
    ancestors: set[str] = set()
    queue: deque[str] = deque([target_node_id])
    while queue:
        cur = queue.popleft()
        for src_id, _, _ in incoming[cur]:
            if src_id not in ancestors:
                ancestors.add(src_id)
                queue.append(src_id)
    return ancestors


def _topological_order(ancestors: set[str], incoming: dict[str, list[tuple[str, str, str]]]) -> list[str]:
    indeg = {nid: 0 for nid in ancestors}
    children: dict[str, list[str]] = {nid: [] for nid in ancestors}
    for nid in ancestors:
        for src_id, _, _ in incoming[nid]:
            if src_id in ancestors:
                indeg[nid] += 1
                children[src_id].append(nid)
    ready = deque(sorted(nid for nid, d in indeg.items() if d == 0))
    order: list[str] = []
    while ready:
        nid = ready.popleft()
        order.append(nid)
        for ch in children[nid]:
            indeg[ch] -= 1
            if indeg[ch] == 0:
                ready.append(ch)
    return order


def _resolve_draft_input_members(
    graph: Graph,
    target_node_id: str,
    *,
    field_index: int | None,
    env: _TrialEvalEnv,
    cache: RoundCache,
    evidence: Evidence,
) -> tuple[Member, ...]:
    nodes = {n.node_id: n for n in graph.nodes}
    target = nodes.get(target_node_id)
    if target is None:
        raise Rejected(Problem("not_found", "草稿中不存在目标节点", node_id=target_node_id))

    incoming: dict[str, list[tuple[str, str, str]]] = {nid: [] for nid in nodes}
    for edge in graph.edges:
        if edge.source_node_id in nodes and edge.target_node_id in nodes and edge.kind == "data":
            incoming[edge.target_node_id].append((edge.source_node_id, edge.source_port_id, edge.target_port_id))

    ancestors = _upstream_ancestors(target_node_id, incoming)
    order = _topological_order(ancestors, incoming)

    now = env.clock.now()
    day = now.astimezone(BEIJING).date()
    port_rows: dict[tuple[str, str], tuple[Member, ...]] = {}
    source_snapshots: dict[str, frozenset[Security]] = {}
    source_publications = EphemeralPublications()

    for nid in order:
        node = nodes[nid]
        cfg = node.config
        if isinstance(cfg, SecuritiesNode):
            port_rows[nid, "out"] = tuple(
                Member(sec, (), {}, (), None, None, None, None).with_name(sec.name or env.market.cached_name(sec))
                for sec in sorted(cfg.securities, key=order_key)
            )
        elif isinstance(cfg, WatchlistNode):
            if env.watchlists is None:
                raise Rejected(Problem("read_failed", "股票池服务不可用", node_id=nid))
            _, members = env.watchlists.read_members(cfg.watchlist_id, now=now)
            port_rows[nid, "out"] = tuple(
                Member(
                    wm.security,
                    wm.source_ids,
                    {},
                    (),
                    None,
                    None,
                    None,
                    None,
                    watchlist_snapshot=wm,
                ).with_name(wm.security.name or env.market.cached_name(wm.security))
                for wm in members
            )
        elif isinstance(cfg, PositionsNode):
            positions = env._ledger.positions if False else None
            _ = positions
            with env._uow.read() as tx:
                held_positions = env._ledger.positions(tx, cfg.unit_ids)
            by_sec: dict[Security, list[MemberHolding]] = {}
            for p in sorted(held_positions, key=lambda item: order_key(item.position)):
                sec = p.position.security
                by_sec.setdefault(sec, []).append(
                    MemberHolding(p.position.unit_id, p.shares, p.sellable_shares, p.cost_price)
                )
            port_rows[nid, "out"] = tuple(
                Member(
                    sec,
                    (),
                    {},
                    (),
                    None,
                    None,
                    None,
                    sum(h.shares for h in holdings),
                    holdings=tuple(holdings),
                ).with_name(sec.name or env.market.cached_name(sec))
                for sec, holdings in sorted(by_sec.items(), key=lambda pair: order_key(pair[0]))
            )
        elif isinstance(cfg, SourceNode):
            if env.sources is None:
                raise Rejected(Problem("read_failed", "选股来源服务不可用", node_id=nid))
            ephemeral_fn = getattr(env.sources, "candidates_ephemeral", None)
            if callable(ephemeral_fn):
                data = ephemeral_fn(cfg.plugin_id, cfg.strategy_id, day, evidence.deadline, source_publications)
            else:
                data = env.sources.candidates(cfg.plugin_id, cfg.strategy_id, day, evidence.deadline)
            if data.status == "pending":
                raise Rejected(
                    data.problem or Problem("missing_input", "选股来源尚未完成发布，请稍后重试", node_id=nid)
                )
            source_ref = f"{data.plugin_id}/{cfg.strategy_id}"
            unique_members = tuple(sorted(set(data.members), key=order_key))
            source_snapshots[source_ref] = frozenset(unique_members)
            port_rows[nid, "out"] = tuple(
                Member(sec, (source_ref,), {}, (), None, None, None, None, strategy_hit_count=1).with_name(
                    sec.name or env.market.cached_name(sec)
                )
                for sec in unique_members
            )
        elif isinstance(cfg, SetNode):
            inputs_in = tuple(
                (tgt_port, port_rows.get((src_id, src_port), ())) for src_id, src_port, tgt_port in incoming[nid]
            )
            port_rows[nid, "out"] = combine(
                cfg,
                inputs_in,
                source_snapshots=source_snapshots,
                required_sources=frozenset(source_snapshots),
            )
        elif isinstance(cfg, ComputeNode):
            in_rows = port_rows.get((incoming[nid][0][0], incoming[nid][0][1]), ()) if incoming[nid] else ()
            snaps = _build_ephemeral_snapshots(env.formulas, uses(cfg))
            port_rows[nid, "out"] = calculate_compute(
                env,
                nid,
                node.name,
                cfg,
                in_rows,
                snaps,
                cache,
                evidence,
                60,
                lambda: None,
            )
        elif isinstance(cfg, RouteNode):
            in_rows = port_rows.get((incoming[nid][0][0], incoming[nid][0][1]), ()) if incoming[nid] else ()
            snaps = _build_ephemeral_snapshots(env.formulas, uses(cfg))
            routed = calculate_route(
                env,
                nid,
                cfg,
                in_rows,
                snaps,
                cache,
                evidence,
                60,
                lambda: None,
            )
            for pid, items in routed.by_port.items():
                port_rows[nid, pid] = items
            port_rows[nid, "incomputable"] = routed.incomputable
        elif isinstance(cfg, SortNode):
            in_rows = port_rows.get((incoming[nid][0][0], incoming[nid][0][1]), ()) if incoming[nid] else ()
            snaps = _build_ephemeral_snapshots(env.formulas, uses(cfg))
            sorted_res = calculate_sort(
                env,
                nid,
                cfg,
                in_rows,
                snaps,
                cache,
                evidence,
                60,
                lambda: None,
            )
            port_rows[nid, "out"] = sorted_res.members
        elif isinstance(cfg, TakeNode):
            in_rows = port_rows.get((incoming[nid][0][0], incoming[nid][0][1]), ()) if incoming[nid] else ()
            valid = tuple(m for m in in_rows if m.problem is None)
            port_rows[nid, "out"] = valid[: cfg.count]

    if not incoming[target_node_id]:
        return ()
    target_inputs = tuple(port_rows.get((src_id, src_port), ()) for src_id, src_port, _ in incoming[target_node_id])
    members = target_inputs[0] if len(target_inputs) == 1 else tuple(m for group in target_inputs for m in group)

    if isinstance(target.config, ComputeNode) and field_index is not None and field_index > 0:
        partial_cfg = ComputeNode("compute", target.config.fields[:field_index])
        snaps = _build_ephemeral_snapshots(env.formulas, uses(partial_cfg))
        members = calculate_compute(
            env,
            target.node_id,
            target.name,
            partial_cfg,
            members,
            snaps,
            cache,
            evidence,
            60,
            lambda: None,
        )
    return members


def _collect_item_inputs(
    member: Member,
    evaluator: BatchEvaluator,
    *,
    reference_security: Security | None,
    param_values: dict[str, float | Problem] | None,
) -> dict[str, float | None]:
    snapshot: dict[str, float | None] = {}
    for sec, prefix in (
        (member.security, ""),
        *(
            (reference_security, f"参考.{reference_security.market}.{reference_security.code}.")
            for _ in (0,)
            if reference_security is not None
        ),
    ):
        for raw_q in evaluator.round_cache.cached_quotes(sec):
            for spec in MARKET_FIELDS_BY_NAME.values():
                if spec.quote_field is None:
                    continue
                if spec.quote_field in ("iopv", "premium_rate"):
                    value = resolve_etf_quote(sec, spec.quote_field, raw_q)
                    if not isinstance(value, Problem):
                        snapshot[f"{prefix}{spec.label}"] = value
                    continue
                v = getattr(raw_q, spec.quote_field, None)
                if v is not None:
                    snapshot[f"{prefix}{spec.label}"] = float(v / 100) if spec.quote_field == "change_pct" else float(v)
    for cv in member.computed_fields:
        snapshot[cv.name] = cv.value
    if param_values:
        for k, v in param_values.items():
            snapshot[f"参数.{k}"] = v if isinstance(v, (int, float)) else None
    return snapshot


def run_batch_trial(
    formulas: FormulaService,
    workflows: WorkflowService | None,
    market: MarketData,
    ledger: Ledger,
    clock: Clock,
    *,
    uow: UnitOfWork | None = None,
    mode: Literal["security", "holding", "collection"],
    security: Security | None = None,
    position: PositionKey | None = None,
    securities: tuple[Security, ...] = (),
    positions: tuple[PositionKey, ...] = (),
    graph: Graph | None = None,
    node_id: str | None = None,
    field_index: int | None = None,
    definition: Definition | None = None,
    use: FormulaUse | None = None,
    expression: ExpressionValue | None = None,
    value_spec: ValueSpec | None = None,
) -> BatchTrialOutcome:
    """
    在单股、单份持仓或工作流草稿节点输入集合上执行只读批量试算，返回逐对象输入、输出与定位错误。
    """
    resolved_uow = _resolve_uow(formulas, workflows, uow)
    raw_sources = workflows.sources if workflows is not None else None
    raw_advice = workflows.advice if workflows is not None else None
    pinned_sources, pinned_market, pinned_advice, release_pins = pin_providers(raw_sources, market, raw_advice)
    try:
        eval_env = _TrialEvalEnv(
            uow=resolved_uow,
            clock=clock,
            formulas=formulas,
            market=pinned_market,
            ledger=ledger,
            execution=workflows.execution if workflows is not None else None,
            sources=pinned_sources,
            watchlists=workflows.watchlists if workflows is not None else None,
            advice=pinned_advice,
        )
        try:
            return _run_batch_trial_pinned(
                eval_env,
                mode=mode,
                security=security,
                position=position,
                securities=securities,
                positions=positions,
                graph=graph,
                node_id=node_id,
                field_index=field_index,
                definition=definition,
                use=use,
                expression=expression,
                value_spec=value_spec,
            )
        except AdvicePending as pending:
            raise Rejected(
                pending.result.problem or Problem("missing_input", "仓位建议尚未完成发布，请稍后重试", node_id=node_id)
            ) from None
    finally:
        release_pins()


def _run_batch_trial_pinned(
    env: _TrialEvalEnv,
    *,
    mode: Literal["security", "holding", "collection"],
    security: Security | None = None,
    position: PositionKey | None = None,
    securities: tuple[Security, ...] = (),
    positions: tuple[PositionKey, ...] = (),
    graph: Graph | None = None,
    node_id: str | None = None,
    field_index: int | None = None,
    definition: Definition | None = None,
    use: FormulaUse | None = None,
    expression: ExpressionValue | None = None,
    value_spec: ValueSpec | None = None,
) -> BatchTrialOutcome:
    now = env.clock.now()
    deadline = now + timedelta(seconds=60)
    evidence = Evidence(deadline)
    cache = RoundCache()

    if mode == "security":
        if security is None:
            raise Rejected(Problem("invalid", "单股试算须指定证券或参考指数", field="security"))
        if not is_market_reference(security):
            raise Rejected(Problem("unsupported", "不支持该证券市场或品种。", subject=security))
        members: tuple[Member, ...] = (
            Member(security, (), {}, (), None, None, None, None).with_name(
                security.name or env.market.cached_name(security)
            ),
        )
    elif mode == "holding":
        if position is None:
            raise Rejected(Problem("invalid", "单份持仓试算须指定交易单元与证券", field="position"))
        members = (_holding_member(env._ledger, env._uow, position),)
    else:
        if graph is not None and node_id is not None:
            members = _resolve_draft_input_members(
                graph,
                node_id,
                field_index=field_index,
                env=env,
                cache=cache,
                evidence=evidence,
            )
        elif securities or positions:
            for sec in securities:
                if not is_market_reference(sec):
                    raise Rejected(Problem("unsupported", "不支持该证券市场或品种。", subject=sec))
            sec_members = tuple(
                Member(sec, (), {}, (), None, None, None, None).with_name(sec.name or env.market.cached_name(sec))
                for sec in securities
            )
            pos_members = tuple(_holding_member(env._ledger, env._uow, pos) for pos in positions)
            members = sec_members + pos_members
        else:
            raise Rejected(Problem("invalid", "集合试算须指定证券列表或草稿节点", field="securities"))

    evaluator = BatchEvaluator(
        env,
        node_id or "trial",
        members,
        cache,
        evidence,
        60,
        lambda: None,
    )

    items: list[TrialItemResult] = []
    ref_security: Security | None = None

    if definition is not None and use is not None:
        validate_definition(definition)
        select(definition, use)
        ref_security = use.security
        all_uses = (
            use,
            *(u for p in use.parameters.values() for u in iter_value_spec_uses(p)),
        )
        snapshots = _build_ephemeral_snapshots(env.formulas, all_uses, override_def=definition)
        snap = snapshots[dump(use)]
        param_values, updated_members = resolve_dynamic_params(
            use, list(members), evaluator, snapshots, rank_data_backed=True, local_computed={}
        )
        has_dyn = any(bool(pv) for pv in param_values.values())
        eval_rows = [updated_members[m.subject] for m in members]
        if not use.outputs:
            leaf_map = evaluator.evaluate_leaf(
                eval_rows,
                snap,
                None,
                security_override=use.security,
                parameter_values=param_values if has_dyn else None,
            )
            for m in members:
                res = leaf_map[m.subject]
                item_inputs = _collect_item_inputs(
                    res.member, evaluator, reference_security=ref_security, param_values=param_values.get(m.subject)
                )
                if res.problem is not None:
                    items.append(
                        TrialItemResult(
                            m.subject, res.member.security.name, "not_computable", item_inputs, {}, None, res.problem
                        )
                    )
                else:
                    matched = bool(res.value)
                    items.append(
                        TrialItemResult(
                            m.subject,
                            res.member.security.name,
                            "matched" if matched else "not_matched",
                            item_inputs,
                            {},
                            matched,
                            None,
                        )
                    )
        else:
            multi = evaluator.evaluate_formula_multi(
                eval_rows,
                snap,
                security_override=use.security,
                parameter_values=param_values if has_dyn else None,
            )
            for m in members:
                updated, out_map, prob = multi[m.subject]
                item_inputs = _collect_item_inputs(
                    updated, evaluator, reference_security=ref_security, param_values=param_values.get(m.subject)
                )
                if prob is not None or out_map is None:
                    items.append(
                        TrialItemResult(m.subject, updated.security.name, "not_computable", item_inputs, {}, None, prob)
                    )
                else:
                    items.append(
                        TrialItemResult(m.subject, updated.security.name, "ok", item_inputs, out_map, None, None)
                    )
    else:
        spec_to_eval: ValueSpec | None = value_spec or expression
        if spec_to_eval is None:
            raise Rejected(Problem("invalid", "须提供待试算的公式、内联表达式或 ValueSpec", field="expression"))
        if isinstance(spec_to_eval, ExpressionValue):
            ref_security = spec_to_eval.security
            ext_vars = {cv.name for m in members for cv in m.computed_fields} | set(BUILTIN_EXPRESSION_FIELD_MAP)
            compile_expression(
                spec_to_eval.text,
                spec_to_eval.input_spec or DEFAULT_EXPRESSION_INPUT_SPEC,
                external_variables=ext_vars,
            )
        elif isinstance(spec_to_eval, FieldRefValue):
            ref_security = spec_to_eval.security
        elif isinstance(spec_to_eval, FormulaOutputValue):
            ref_security = spec_to_eval.use.security
        snapshots = _build_ephemeral_snapshots(
            env.formulas, tuple(iter_value_spec_uses(spec_to_eval)), override_def=definition
        )
        evaluated = evaluate_operand(
            spec_to_eval, list(members), evaluator, snapshots, rank_data_backed=True, local_computed={}
        )
        for m in members:
            res = evaluated[m.subject]
            item_inputs = _collect_item_inputs(
                res.member, evaluator, reference_security=ref_security, param_values=None
            )
            if res.problem is not None or res.value is None:
                items.append(
                    TrialItemResult(
                        m.subject, res.member.security.name, "not_computable", item_inputs, {}, None, res.problem
                    )
                )
            else:
                out_name = (
                    spec_to_eval.output or "信号"
                    if isinstance(spec_to_eval, FormulaOutputValue)
                    else spec_to_eval.field
                    if isinstance(spec_to_eval, FieldRefValue)
                    else "结果"
                )
                items.append(
                    TrialItemResult(
                        m.subject, res.member.security.name, "ok", item_inputs, {out_name: res.value}, None, None
                    )
                )

    evaluator.finalize_evidence(item.subject for item in items if item.status != "not_computable")
    return BatchTrialOutcome(
        evaluated_at=now,
        reference_security=ref_security,
        items=tuple(items),
        stamps=tuple(evidence.stamps.values()),
    )


__all__ = [
    "BatchTrialOutcome",
    "TrialItemResult",
    "run_batch_trial",
]
