from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Literal, cast

from contracts.common import BEIJING, Clock, PositionKey, Problem, Rejected, Security, Subject, is_market_reference
from contracts.data import MarketData, Stamp
from contracts.formulas import (
    Definition,
    ExpressionValue,
    FieldRefValue,
    FormulaOutputValue,
    FormulaSnapshot,
    FormulaUse,
    ValueSpec,
    iter_value_spec_uses,
)
from contracts.ledger import Ledger
from contracts.sources import EphemeralPublications
from contracts.workflows import (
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
from factors.service import FormulaService
from factors.validation import compile_expression, dependencies, select, validate_definition
from scheduler.calculation import (
    Evidence,
    RoundCache,
    _BatchEvaluator,
    _evaluate_operand,
    _resolve_dynamic_params,
    calculate,
    calculate_compute,
    calculate_route,
    global_control_member,
)
from scheduler.collections import combine, order_key
from scheduler.fields import (
    BUILTIN_EXPRESSION_FIELD_MAP,
    MARKET_BREADTH_FIELDS_BY_NAME,
    MARKET_FIELDS_BY_NAME,
    is_breadth_only_deps,
)
from scheduler.graph import DEFAULT_EXPRESSION_INPUT_SPEC, uses
from scheduler.runner import PinnedServiceView, pin_providers
from scheduler.service import WorkflowService
from scheduler.store import dump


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


def _holding_member(ledger: Ledger, uow: object, position: PositionKey) -> Member:
    with cast(FormulaService, uow).uow.read() as tx:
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
    formulas: FormulaService,
    workflows: WorkflowService | None,
    market: MarketData,
    ledger: Ledger,
    clock: Clock,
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

    proxy_service = SimpleNamespace(
        clock=clock,
        formulas=formulas,
        market=market,
        ledger=ledger,
        uow=formulas.uow,
        sources=workflows.sources if workflows is not None else None,
        watchlists=workflows.watchlists if workflows is not None else None,
    )
    now = clock.now()
    day = now.astimezone(BEIJING).date()
    port_rows: dict[tuple[str, str], tuple[Member, ...]] = {}
    source_snapshots: dict[str, frozenset[Security]] = {}
    source_publications = EphemeralPublications()

    for nid in order:
        node = nodes[nid]
        cfg = node.config
        if isinstance(cfg, SecuritiesNode):
            port_rows[nid, "out"] = tuple(
                Member(sec, (), {}, (), None, None, None, None).with_name(sec.name or market.cached_name(sec))
                for sec in sorted(cfg.securities, key=order_key)
            )
        elif isinstance(cfg, WatchlistNode):
            if proxy_service.watchlists is None:
                raise Rejected(Problem("read_failed", "股票池服务不可用", node_id=nid))
            _, members = proxy_service.watchlists.read_members(cfg.watchlist_id, now=now)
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
                ).with_name(wm.security.name or market.cached_name(wm.security))
                for wm in members
            )
        elif isinstance(cfg, PositionsNode):
            with formulas.uow.read() as tx:
                positions = ledger.positions(tx, cfg.unit_ids)
            by_sec: dict[Security, list[MemberHolding]] = {}
            for p in sorted(positions, key=lambda item: order_key(item.position)):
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
                ).with_name(sec.name or market.cached_name(sec))
                for sec, holdings in sorted(by_sec.items(), key=lambda pair: order_key(pair[0]))
            )
        elif isinstance(cfg, SourceNode):
            if proxy_service.sources is None:
                raise Rejected(Problem("read_failed", "选股来源服务不可用", node_id=nid))
            data = proxy_service.sources.candidates_ephemeral(
                cfg.plugin_id,
                cfg.strategy_id,
                day,
                evidence.deadline,
                source_publications,
            )
            if data.status == "pending":
                raise Rejected(
                    data.problem or Problem("missing_input", "选股来源尚未完成发布，请稍后重试", node_id=nid)
                )
            source_ref = f"{data.plugin_id}/{cfg.strategy_id}"
            unique_members = tuple(sorted(set(data.members), key=order_key))
            source_snapshots[source_ref] = frozenset(unique_members)
            port_rows[nid, "out"] = tuple(
                Member(sec, (source_ref,), {}, (), None, None, None, None, strategy_hit_count=1).with_name(
                    sec.name or market.cached_name(sec)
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
            snaps = _build_ephemeral_snapshots(formulas, uses(cfg))
            port_rows[nid, "out"] = calculate_compute(
                cast(WorkflowService, proxy_service),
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
            snaps = _build_ephemeral_snapshots(formulas, uses(cfg))
            routed = calculate_route(
                cast(WorkflowService, proxy_service),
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
            snaps = _build_ephemeral_snapshots(formulas, uses(cfg))
            port_rows[nid, "out"] = calculate(
                cast(WorkflowService, proxy_service),
                nid,
                cfg,
                in_rows,
                snaps,
                cache,
                evidence,
                60,
                lambda: None,
            )
        elif isinstance(cfg, TakeNode):
            in_rows = port_rows.get((incoming[nid][0][0], incoming[nid][0][1]), ()) if incoming[nid] else ()
            valid = tuple(m for m in in_rows if m.problem is None)
            port_rows[nid, "out"] = valid[: cfg.count]

    if isinstance(target.config, (ComputeNode, RouteNode)) and target.config.flow_mode == "control":
        start_incoming: dict[str, list[tuple[str, str]]] = {nid: [] for nid in nodes}
        for edge in graph.edges:
            if edge.source_node_id in nodes and edge.target_node_id in nodes and edge.kind == "start":
                start_incoming[edge.target_node_id].append((edge.source_node_id, edge.source_port_id))
        scalar_order: list[str] = []
        visited: set[str] = set()

        def _visit_start(nid: str) -> None:
            for src_id, _ in start_incoming.get(nid, ()):
                if src_id not in visited:
                    visited.add(src_id)
                    _visit_start(src_id)
                    scalar_order.append(src_id)

        _visit_start(target_node_id)
        scalars_by_node: dict[str, tuple] = {}
        for nid in scalar_order:
            n = nodes[nid]
            if isinstance(n.config, ComputeNode):
                if n.config.flow_mode == "control":
                    up_scalars = tuple(
                        cv for src_id, _ in start_incoming.get(nid, ()) for cv in scalars_by_node.get(src_id, ())
                    )
                    in_rows: tuple[Member, ...] = (global_control_member(up_scalars),)
                else:
                    in_rows = _resolve_draft_input_members(
                        graph,
                        nid,
                        field_index=None,
                        formulas=formulas,
                        workflows=workflows,
                        market=market,
                        ledger=ledger,
                        clock=clock,
                        cache=cache,
                        evidence=evidence,
                    )
                snaps = _build_ephemeral_snapshots(formulas, uses(n.config))
                res_members = calculate_compute(
                    cast(WorkflowService, proxy_service),
                    nid,
                    n.name,
                    n.config,
                    in_rows,
                    snaps,
                    cache,
                    evidence,
                    60,
                    lambda: None,
                )
                scalars_by_node[nid] = res_members[0].computed_fields if res_members else ()
            else:
                scalars_by_node[nid] = tuple(
                    cv for src_id, _ in start_incoming.get(nid, ()) for cv in scalars_by_node.get(src_id, ())
                )
        upstream_scalars = tuple(
            cv for src_id, _ in start_incoming.get(target_node_id, ()) for cv in scalars_by_node.get(src_id, ())
        )
        members = (global_control_member(upstream_scalars),)
        if isinstance(target.config, ComputeNode) and field_index is not None and field_index > 0:
            partial_cfg = ComputeNode("compute", target.config.fields[:field_index], flow_mode="control")
            snaps = _build_ephemeral_snapshots(formulas, uses(partial_cfg))
            members = calculate_compute(
                cast(WorkflowService, proxy_service),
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

    if not incoming[target_node_id]:
        return ()
    target_inputs = tuple(port_rows.get((src_id, src_port), ()) for src_id, src_port, _ in incoming[target_node_id])
    members = target_inputs[0] if len(target_inputs) == 1 else tuple(m for group in target_inputs for m in group)

    if isinstance(target.config, ComputeNode) and field_index is not None and field_index > 0:
        partial_cfg = ComputeNode("compute", target.config.fields[:field_index])
        snaps = _build_ephemeral_snapshots(formulas, uses(partial_cfg))
        members = calculate_compute(
            cast(WorkflowService, proxy_service),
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
    evaluator: _BatchEvaluator,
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
                v = getattr(raw_q, spec.quote_field, None)
                if v is not None:
                    snapshot[f"{prefix}{spec.label}"] = float(v / 100) if spec.quote_field == "change_pct" else float(v)
    for cv in member.computed_fields:
        snapshot[cv.name] = cv.value
    cached_breadth = evaluator.round_cache.cached_market_breadth()
    if cached_breadth is not None:
        for spec in MARKET_BREADTH_FIELDS_BY_NAME.values():
            bv = getattr(cached_breadth, spec.field, None)
            if bv is not None:
                snapshot[spec.label] = float(bv)
    if param_values:
        for k, v in param_values.items():
            snapshot[f"参数.{k}"] = v if isinstance(v, (int, float)) else None
    return snapshot


def _is_breadth_trial(definition: Definition | None, use: FormulaUse | None, spec: ValueSpec | None) -> bool:
    if definition is not None and use is not None:
        deps = dependencies(select(definition, use))
        return is_breadth_only_deps(deps) and not deps.dynamic_parameters
    if isinstance(spec, ExpressionValue):
        return is_breadth_only_deps(
            compile_expression(spec.text, spec.input_spec or DEFAULT_EXPRESSION_INPUT_SPEC).deps
        )
    return isinstance(spec, FieldRefValue) and spec.namespace == "market_breadth"


def run_batch_trial(
    formulas: FormulaService,
    workflows: WorkflowService | None,
    market: MarketData,
    ledger: Ledger,
    clock: Clock,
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
    """
    在单股、单份持仓或工作流草稿节点输入集合上执行只读批量试算，返回逐对象输入、输出与定位错误。
    """
    raw_sources = workflows.sources if workflows is not None else None
    pinned_sources, pinned_market, release_pins = pin_providers(raw_sources, market)
    try:
        return _run_batch_trial_pinned(
            formulas,
            cast(
                WorkflowService | None,
                PinnedServiceView(workflows, sources=pinned_sources, market=pinned_market)
                if workflows is not None
                else None,
            ),
            pinned_market,
            ledger,
            clock,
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
    finally:
        release_pins()


def _run_batch_trial_pinned(
    formulas: FormulaService,
    workflows: WorkflowService | None,
    market: MarketData,
    ledger: Ledger,
    clock: Clock,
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
    now = clock.now()
    deadline = now + timedelta(seconds=60)
    evidence = Evidence(deadline)
    cache = RoundCache()

    if mode == "security" and security is None:
        if not _is_breadth_trial(definition, use, value_spec or expression):
            raise Rejected(Problem("invalid", "单股试算须指定证券或参考指数", field="security"))
        members: tuple[Member, ...] = (global_control_member(),)
    elif mode == "security" and security is not None:
        if not is_market_reference(security):
            raise Rejected(Problem("unsupported", "不支持该证券市场或品种。", subject=security))
        members = (
            Member(security, (), {}, (), None, None, None, None).with_name(
                security.name or market.cached_name(security)
            ),
        )
    elif mode == "holding":
        if position is None:
            raise Rejected(Problem("invalid", "单份持仓试算须指定交易单元与证券", field="position"))
        members = (_holding_member(ledger, formulas, position),)
    else:
        if graph is not None and node_id is not None:
            members = _resolve_draft_input_members(
                graph,
                node_id,
                field_index=field_index,
                formulas=formulas,
                workflows=workflows,
                market=market,
                ledger=ledger,
                clock=clock,
                cache=cache,
                evidence=evidence,
            )
        elif securities or positions:
            sec_members = tuple(
                Member(sec, (), {}, (), None, None, None, None).with_name(sec.name or market.cached_name(sec))
                for sec in securities
            )
            pos_members = tuple(_holding_member(ledger, formulas, pos) for pos in positions)
            members = sec_members + pos_members
        else:
            raise Rejected(Problem("invalid", "集合试算须指定证券列表或草稿节点", field="securities"))

    proxy_service = SimpleNamespace(
        clock=clock,
        formulas=formulas,
        market=market,
        ledger=ledger,
        uow=formulas.uow,
        sources=workflows.sources if workflows is not None else None,
        watchlists=workflows.watchlists if workflows is not None else None,
    )
    evaluator = _BatchEvaluator(
        cast(WorkflowService, proxy_service),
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
        snapshots = _build_ephemeral_snapshots(formulas, all_uses, override_def=definition)
        snap = snapshots[dump(use)]
        param_values, updated_members = _resolve_dynamic_params(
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
                spec_to_eval.text, spec_to_eval.input_spec or DEFAULT_EXPRESSION_INPUT_SPEC, external_variables=ext_vars
            )
        elif isinstance(spec_to_eval, FieldRefValue):
            ref_security = spec_to_eval.security
        elif isinstance(spec_to_eval, FormulaOutputValue):
            ref_security = spec_to_eval.use.security
        snapshots = _build_ephemeral_snapshots(
            formulas, tuple(iter_value_spec_uses(spec_to_eval)), override_def=definition
        )
        evaluated = _evaluate_operand(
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
