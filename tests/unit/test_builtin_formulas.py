from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from math import sqrt
from unittest.mock import Mock

import pytest
from tradedag_sdk.data import DragonBoard, InputSpec, LimitBasis, LimitEvent, LimitEvents, Quote, SecurityFacts

from tests.support.market_fake import configure_batches
from tests.unit._helpers import ReferencesView
from tests.unit.test_formula_engine import NOW, SECURITY, STAMP, expression, fixture
from tradedag.formula.builtins import BUILTIN_FORMULAS
from tradedag.formula.engine import evaluate, matches
from tradedag.formula.models import (
    CompareCondition,
    ConstantValue,
    FormulaInputs,
    FormulaOutputValue,
    FormulaSnapshot,
    FormulaUse,
    KlineInput,
    PositionContext,
)
from tradedag.formula.service import FormulaService
from tradedag.formula.validation import dependencies, select, validate_definition
from tradedag.kernel.types import PositionKey, Rejected
from tradedag.market.models import MarketData
from tradedag.platform.db.cluster import WorkbenchDatabase
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.workflow.graph import dump
from tradedag.workflow.models import (
    Comparison,
    ConditionGroup,
    ConditionNode,
    Member,
    RouteNode,
    RouteRule,
)
from tradedag.workflow.nodes.common import Evidence, RoundCache
from tradedag.workflow.nodes.route import calculate_route
from tradedag.workflow.service import WorkflowService

CATALOG = {d.formula_id.removeprefix("builtin-"): d for d in BUILTIN_FORMULAS}


def test_listing_age_is_in_calendar_days_and_missing_is_not_zero():
    snapshot, inputs = expression("结果:FINANCE(42);")
    facts = SecurityFacts(replace(SECURITY, name="普通股"), STAMP, True, False, False, D(10000000), D(20000000), STAMP)
    with pytest.raises(Rejected) as failure:
        evaluate(snapshot, replace(inputs, facts=facts))
    assert failure.value.problem.code == "missing_input"
    facts = replace(facts, listing_date=STAMP.trading_date - timedelta(days=63))
    assert evaluate(snapshot, replace(inputs, facts=facts)) == {"结果": 63}


def prepared(key: str, output: str | None):
    definition = CATALOG[key]
    snapshot, inputs = fixture(definition, output, 100, volume=40000)
    history = replace(inputs.history, bars=tuple(replace(b, high=D(12)) for b in inputs.history.bars))
    quote = Quote(SECURITY, STAMP, D(12), D(10), D(10), D("0.20"), (), (), None, D(15), D(200000), D(2400000), None, ())
    quote = replace(quote, auction_amount=D(100000), main_net_inflow=D(5000), flow_stamp=STAMP)
    facts = SecurityFacts(
        replace(SECURITY, name="普通股"),
        STAMP,
        True,
        False,
        False,
        D(10000000),
        D(20000000),
        STAMP,
        industry="云服务",
        blocks=frozenset({"云服务", "人工智能"}),
        upper_limit=D(11),
        lower_limit=D(9),
    )
    if key == "dragon-board":
        dates = tuple(NOW.date() - timedelta(days=offset) for offset in reversed(range(10)))
        spec = InputSpec("day", "none", False, 10)
        history = replace(
            history,
            spec=spec,
            bars=tuple(
                replace(bar, start=NOW - timedelta(days=offset), end=NOW - timedelta(days=offset) + timedelta(hours=1))
                for bar, offset in zip(history.bars[-10:], reversed(range(10)), strict=True)
            ),
        )
        snapshot = replace(snapshot, use=replace(snapshot.use, inputs=KlineInput("day", "none", False, None)))
        inputs = replace(
            inputs,
            dragon_boards=tuple(
                DragonBoard(STAMP, day, frozenset({SECURITY}) if index % 2 else frozenset())
                for index, day in enumerate(dates)
            ),
        )
    if key == "high-drawdown" and output in {"自买入回撤", "日内高点浮盈"}:
        subject = PositionKey("unit", SECURITY)
        inputs = replace(
            inputs, subject=subject, position=PositionContext(subject, D(10), NOW.date(), 3, D("0.2"), D(15))
        )
    if key in {"limit-up-events", "limit-status"}:
        dates = tuple(NOW.date() - timedelta(days=offset) for offset in (4, 3, 2, 1, 0))
        spec = InputSpec("day", "none", False, len(dates))
        history = replace(
            history,
            spec=spec,
            bars=tuple(
                replace(
                    bar,
                    start=bar.start.replace(year=day.year, month=day.month, day=day.day),
                    end=bar.end.replace(year=day.year, month=day.month, day=day.day),
                )
                for bar, day in zip(history.bars[-len(dates) :], dates, strict=True)
            ),
        )
        out_req = (
            next((o.input_requirement for o in definition.outputs if o.name == output), definition.input_requirement)
            if output is not None
            else definition.input_requirement
        )
        kline = (
            None
            if out_req.mode == "none"
            else KlineInput("day", "none", False, len(dates) if out_req.uses_recursive_window else None)
        )
        snapshot = replace(snapshot, use=replace(snapshot.use, inputs=kline))
        events = tuple(
            LimitEvent(SECURITY, day, "broken" if index == 3 else "sealed", D(100), 2 if index == 3 else 0)
            for index, day in enumerate(dates)
        )
        inputs = replace(inputs, limit_events=LimitEvents(STAMP, frozenset(dates), events, dates))
    return snapshot, replace(inputs, history=history, current=quote, facts=facts)


def test_dragon_board_counts_only_aligned_complete_days():
    snapshot, inputs = prepared("dragon-board", "上榜次数")
    assert evaluate(snapshot, inputs) == {"上榜次数": 5}
    first, *remaining = inputs.dragon_boards
    for wrong in [replace(first, members=None), replace(first, trading_date=NOW.date())]:
        with pytest.raises(Rejected):
            evaluate(snapshot, replace(inputs, dragon_boards=(wrong, *remaining)))


@pytest.mark.parametrize("status,port", [("sealed", "hold"), ("unsealed", "other"), (None, "incomputable")])
def test_closing_limit_trial_and_exclusive_route_use_same_security_evidence(status, port):
    from tradedag.workflow.trial import run_batch_trial

    snapshot, inputs = prepared("limit-status", "收盘涨停")
    day = NOW.date()
    original = LimitEvents(STAMP, frozenset(), (), (day,))
    basis = LimitBasis(
        SECURITY, day, day - timedelta(days=1), D(10), D("0.10"), D(11), D(11 if status == "sealed" else 10), False
    )
    supplement = (
        replace(
            original,
            stamp=replace(STAMP, input_id="derived", limit_basis=(basis,)),
            events=(LimitEvent(SECURITY, day, status),),
        )
        if status
        else original
    )
    service = Mock(spec=WorkflowService, clock=Mock(), formulas=Mock())
    service.clock.now.return_value = NOW
    service.formulas.dependencies.side_effect = lambda d, u: dependencies(select(d, u))
    service.formulas.evaluate.side_effect = evaluate
    market = service.market = Mock(spec_set=MarketData)
    market.history.return_value = inputs.history
    market.history_many.side_effect = lambda secs, spec, as_of, dl, **kw: {sec: inputs.history for sec in secs}
    market.previous_trading_days.return_value = (day,)
    market.limit_events.return_value = original
    market.supplement_limit_events.return_value = supplement
    condition = CompareCondition(FormulaOutputValue(snapshot.use, "收盘涨停"), Comparison("eq", ConstantValue(1), None))
    config = RouteNode(
        "route", (RouteRule("hold", "延期", ConditionGroup("all", (condition,))),), match_mode="exclusive"
    )
    member = Member(PositionKey("unit", SECURITY), (), (), None, None, None, None)
    evidence = Evidence(NOW + timedelta(minutes=1))
    cache = RoundCache()
    for _ in range(2):
        routed = calculate_route(
            service, "node", config, (member,), {dump(snapshot.use): snapshot}, cache, evidence, 5, lambda: None
        )
        members = routed.incomputable if status is None else routed.by_port[port]
        assert members[0].subject == member.subject
    market.supplement_limit_events.assert_called_once_with(SECURITY, original, NOW, evidence.deadline)
    outcome = run_batch_trial(
        service.formulas,
        None,
        market,
        Mock(),
        service.clock,
        mode="security",
        securities=(SECURITY,),
        definition=snapshot.definition,
        use=snapshot.use,
    )
    (item,) = outcome.items
    if status is None:
        assert item.status == "not_computable"
        assert item.problem is not None and item.problem.code == "missing_input"
    else:
        assert item.status == "ok"
        assert item.outputs == {"收盘涨停": float(status == "sealed")}
        assert supplement.stamp in outcome.stamps and original.stamp in outcome.stamps
        assert evidence.stamps["derived"].limit_basis == (basis,)


def test_conflicting_limit_events_remain_unknown_in_either_order():
    snapshot, inputs = prepared("limit-status", "收盘涨停")
    events = inputs.limit_events
    assert events is not None
    sealed = events.events[-1]
    broken = replace(sealed, status="broken")
    for pair in ((sealed, broken), (broken, sealed)):
        with pytest.raises(Rejected, match="涨停事件记录冲突") as error:
            evaluate(snapshot, replace(inputs, limit_events=replace(events, events=pair)))
        assert error.value.problem.field == "sealed"


def test_price_comparison_does_not_fill_seal_amount_or_break_count():
    for key, output in [("limit-up-events", "炸板次数"), ("limit-status", "封单额")]:
        snapshot, inputs = prepared(key, output)
        window = inputs.limit_events
        event = LimitEvent(SECURITY, NOW.date(), "unsealed")
        with pytest.raises(Rejected) as error:
            evaluate(snapshot, replace(inputs, limit_events=replace(window, events=(*window.events[:-1], event))))
        assert error.value.problem.code == "missing_input"
        assert not dependencies(select(snapshot.definition, snapshot.use)).needs_sealed


def test_resealed_days_contribute_breaks_and_missing_counts_are_unknown():
    snapshot, inputs = prepared("limit-up-events", "炸板次数")
    window = inputs.limit_events
    assert window is not None
    changed = (*window.events[:-1], replace(window.events[-1], broken_count=3))
    assert evaluate(snapshot, replace(inputs, limit_events=replace(window, events=changed))) == {"炸板次数": 5}
    with pytest.raises(Rejected):
        evaluate(
            snapshot, replace(inputs, limit_events=replace(window, events=(replace(changed[-1], broken_count=None),)))
        )


def test_seal_ratio_uses_completed_daily_amount_not_live_quote():
    snapshot, inputs = prepared("limit-status", "封成比")
    assert evaluate(snapshot, replace(inputs, current=None)) == {"封成比": pytest.approx(100 / 480000)}


def test_streak_requires_a_known_start_but_recovers_after_a_known_false():
    snapshot, inputs = prepared("limit-up-events", "连板数")
    window = inputs.limit_events
    assert window is not None
    assert evaluate(snapshot, inputs) == {"连板数": 1}
    all_sealed = tuple(replace(event, status="sealed") for event in window.events)
    with pytest.raises(Rejected) as no_start:
        evaluate(snapshot, replace(inputs, limit_events=replace(window, events=all_sealed)))
    assert no_start.value.problem.code == "warmup_short"
    partial = replace(window, complete_days=frozenset(), events=window.events[-2:])
    assert evaluate(snapshot, replace(inputs, limit_events=partial)) == {"连板数": 1}


@pytest.mark.parametrize(
    ("block", "blocks", "expected"),
    [
        ("云服务", frozenset({"云服务", "人工智能"}), 1),
        ("人工智能", frozenset({"云服务", "人工智能"}), 1),
        ("云服务商", frozenset({"云服务", "人工智能"}), 0),
        ("服务", frozenset({"云服务", "人工智能"}), 0),
    ],
)
def test_inblock_formula_matches_exact_block_name(block, blocks, expected):
    snapshot, inputs = expression(f"结果:INBLOCK('{block}');")
    facts = SecurityFacts(SECURITY, STAMP, None, None, None, blocks=blocks)
    assert evaluate(snapshot, replace(inputs, facts=facts)) == {"结果": expected}


@pytest.mark.parametrize("blocks", [None, frozenset()])
def test_missing_blocks_is_not_a_negative_match(blocks):
    snapshot, inputs = expression("结果:NOT(INBLOCK('云服务'));")
    facts = SecurityFacts(SECURITY, STAMP, None, None, None, blocks=blocks)
    with pytest.raises(Rejected) as exc:
        evaluate(snapshot, replace(inputs, facts=facts))
    assert exc.value.problem.field == "blocks"


@pytest.mark.parametrize("block", ["", " ", "   "])
def test_inblock_formula_rejects_blank_blocks(block):
    with pytest.raises(Rejected):
        evaluate(*expression(f"结果:INBLOCK('{block}');"))


@pytest.mark.parametrize("definition", CATALOG.values(), ids=lambda d: d.formula_id)
def test_every_builtin_formula_compiles_and_evaluates(definition):
    validate_definition(definition)
    key = definition.formula_id.removeprefix("builtin-")
    if not definition.outputs:
        matches(*prepared(key, None))
    for output in definition.outputs:
        snapshot, inputs = prepared(key, output.name)
        if key == "listing-age":
            inputs = replace(inputs, facts=replace(inputs.facts, listing_date=STAMP.trading_date))
            inputs = replace(inputs, facts=replace(inputs.facts, finance_stamp=STAMP))
        evaluate(snapshot, inputs)


@pytest.mark.parametrize(
    "key,output,expected",
    [
        ("high-drawdown", "自买入回撤", 0.2),
        ("limit-status", "封单额", 100),
        ("limit-status", "封成比", 100 / 480000),
        ("limit-up-events", "涨停次数", 4),
        ("limit-up-events", "连板数", 1),
        ("limit-up-events", "炸板次数", 2),
        ("open-auction", "开盘涨幅", 0),
        ("range", "总市值", 240_000_000),
        ("range", "流通市值", 120_000_000),
        ("limit-status", "距涨停", -0.1),
        ("vwap-deviation", "均价", 12),
        ("turnover-range", "实时换手", 0.02),
        ("turnover-range", "竞价换手率", 0.001),
        ("turnover-range", "末根换手", 0.004),
        ("turnover-range", "前期均值", 0.001),
        ("turnover-range", "放量倍数", 4),
        ("n-day-change", "涨幅", 0.2),
        ("drawdown-from-n-high", "回撤", 0),
        ("ma-bull", "多头", 1),
        ("macd-cross", "金叉", 1),
        ("kdj", "金叉", 1),
        ("rsi", "RSI", 100),
        ("boll-position", "位置", (1.9 + 2 * sqrt(0.2)) / (4 * sqrt(0.2)) * 100),
        ("below-ma", "突破", 1),
        ("below-ma", "偏离", 12 / 10.4 - 1),
        ("price-deviation", "偏离率", 0.2),
        ("high-drawdown", "日内回撤", 0.2),
        ("high-drawdown", "日内高点浮盈", 0.5),
    ],
)
def test_numeric_units_and_indicators(key, output, expected):
    assert next(iter(evaluate(*prepared(key, output)).values())) == pytest.approx(expected)


@pytest.mark.parametrize("key", ["macd-cross", "kdj"])
@pytest.mark.parametrize("output,close", [("金叉", 12), ("死叉", 8)])
def test_cross_signal_looks_back_within_selected_bars(key, output, close):
    snapshot, inputs = prepared(key, output)
    bars = inputs.history.bars
    bars = (*bars[:-2], replace(bars[-2], close=D(close)), replace(bars[-1], close=D(close)))
    inputs = replace(inputs, history=replace(inputs.history, bars=bars))
    assert evaluate(snapshot, inputs) == {output: 0}
    use = replace(snapshot.use, parameters={**snapshot.use.parameters, "WITHIN": ConstantValue(2)})
    assert evaluate(replace(snapshot, use=use), inputs) == {output: 1}


def _conditions(
    snapshot: FormulaSnapshot, inputs: FormulaInputs, conditions: tuple[ConditionNode, ...]
) -> tuple[bool, ...]:
    from tradedag.workflow.nodes.common import NodeEvalEnv

    service = Mock(spec=NodeEvalEnv, clock=Mock(), formulas=Mock(), market=Mock())
    service.clock.now.return_value = NOW
    service.formulas.dependencies.side_effect = lambda definition, use: dependencies(select(definition, use))
    service.formulas.evaluate.side_effect = evaluate
    service.formulas.matches.side_effect = matches
    service.market.cached_name.return_value = None
    service.market.history.side_effect = lambda sec, spec, as_of, dl: inputs.history
    service.market.history_many.side_effect = lambda secs, spec, as_of, dl, **kw: {sec: inputs.history for sec in secs}
    service.market.quote_many.side_effect = lambda secs, dl, *, fields: {sec: inputs.current for sec in secs}
    service.market.facts_many.side_effect = lambda secs, dl, *, fields: {sec: inputs.facts for sec in secs}
    service.read_position_context.side_effect = lambda sub, day, last, *, need_held_days: inputs.position

    from tradedag.workflow.models import iter_conditions, iter_value_spec_uses

    member = Member(inputs.subject, (), (), None, None, None, None)
    results: list[bool] = []
    for cond in conditions:
        group = cond if isinstance(cond, ConditionGroup) else ConditionGroup("all", (cond,))
        snaps = {dump(snapshot.use): snapshot}
        for leaf in iter_conditions(group):
            for u in iter_value_spec_uses(leaf.left):
                snaps[dump(u)] = replace(snapshot, use=u)
        config = RouteNode("route", (RouteRule("rule-1", "满足", group),), match_mode="exclusive")
        routed = calculate_route(
            service,
            "route",
            config,
            (member,),
            snaps,
            RoundCache(),
            Evidence(NOW + timedelta(minutes=1)),
            60,
            lambda: None,
        )
        results.append(bool(routed.by_port["rule-1"]))
    return tuple(results)


@pytest.mark.parametrize(
    "value,expected",
    [("-0.03", (True, False)), ("-0.0299", (False, False)), ("0.05", (False, True)), ("0.0499", (False, False))],
)
def test_position_return_workflow_thresholds_include_equality(value, expected):
    snapshot, inputs = expression("结果:持仓收益率;")
    subject = PositionKey("unit", SECURITY)
    inputs = replace(
        inputs,
        subject=subject,
        history=None,
        current=Quote(
            SECURITY,
            STAMP,
            D(12),
            D(10),
            D(10),
            D("0.20"),
            (),
            (),
            None,
            D(15),
            D(200000),
            D(2400000),
            D(9),
            (),
        ),
        position=PositionContext(subject, D(10), NOW.date(), 3, D(value)),
    )
    assert (
        _conditions(
            snapshot,
            inputs,
            (
                CompareCondition(
                    FormulaOutputValue(snapshot.use, snapshot.use.outputs[0]),
                    Comparison("le", ConstantValue(-0.03), None),
                ),
                CompareCondition(
                    FormulaOutputValue(snapshot.use, snapshot.use.outputs[0]),
                    Comparison("ge", ConstantValue(0.05), None),
                ),
            ),
        )
        == expected
    )
    with pytest.raises(Rejected):
        evaluate(snapshot, replace(inputs, subject=SECURITY, position=None))


def test_held_days_use_position_without_quote_and_missing_days_are_not_zero():
    snapshot, inputs = expression("结果:持有交易日数;")
    subject = PositionKey("unit", SECURITY)
    inputs = replace(
        inputs,
        subject=subject,
        history=None,
        current=None,
        position=PositionContext(subject, D(10), NOW.date(), 3, None),
    )
    for days in (0, 2, 3):
        assert (
            next(iter(evaluate(snapshot, replace(inputs, position=replace(inputs.position, held_days=days))).values()))
            == days
        )
    with pytest.raises(Rejected):
        evaluate(snapshot, replace(inputs, position=replace(inputs.position, held_days=None)))


def test_below_ma_deviation_compares_live_price_against_last_window_ma():
    snapshot, inputs = prepared("below-ma", "偏离")
    inputs = replace(
        inputs, history=replace(inputs.history, bars=tuple(replace(b, close=D(12)) for b in inputs.history.bars))
    )
    for price, expected_pct in (("11.88", -0.01), ("11.87", 11.87 / 12 - 1)):
        assert next(
            iter(evaluate(snapshot, replace(inputs, current=replace(inputs.current, last=D(price)))).values())
        ) == pytest.approx(expected_pct)
    assert inputs.history.bars[-1].close == 12


@pytest.mark.parametrize("price,expected", [("9", (True, False)), ("8.99", (False, True)), ("9.01", (True, False))])
def test_vwap_deviation_workflow_can_select_both_sides(price, expected):
    snapshot, inputs = prepared("vwap-deviation", "偏离")
    inputs = replace(inputs, current=replace(inputs.current, last=D(price)))
    assert (
        _conditions(
            snapshot,
            inputs,
            (
                CompareCondition(
                    FormulaOutputValue(snapshot.use, snapshot.use.outputs[0]),
                    Comparison("ge", ConstantValue(-0.25), None),
                ),
                CompareCondition(
                    FormulaOutputValue(snapshot.use, snapshot.use.outputs[0]),
                    Comparison("lt", ConstantValue(-0.25), None),
                ),
            ),
        )
        == expected
    )


@pytest.mark.parametrize("price,expected", [("14", (True, True)), ("14.01", (True, False)), ("13.99", (False, True))])
def test_intraday_drawdown_workflow_can_limit_or_trigger_at_threshold(price, expected):
    snapshot, inputs = prepared("high-drawdown", "日内回撤")
    inputs = replace(inputs, current=replace(inputs.current, high=D(16), last=D(price)))
    assert (
        _conditions(
            snapshot,
            inputs,
            (
                CompareCondition(
                    FormulaOutputValue(snapshot.use, snapshot.use.outputs[0]),
                    Comparison("le", ConstantValue(0.125), None),
                ),
                CompareCondition(
                    FormulaOutputValue(snapshot.use, snapshot.use.outputs[0]),
                    Comparison("ge", ConstantValue(0.125), None),
                ),
            ),
        )
        == expected
    )


def test_position_intraday_drawdown_workflow_combines_peak_profit_and_drawdown():
    snapshot, inputs = prepared("high-drawdown", "日内高点浮盈")
    use = replace(snapshot.use, outputs=("日内高点浮盈", "日内回撤"))
    snapshot = replace(snapshot, use=use)
    condition = ConditionGroup(
        "all",
        (
            CompareCondition(
                FormulaOutputValue(replace(use, outputs=("日内高点浮盈",)), "日内高点浮盈"),
                Comparison("ge", ConstantValue(0.02), None),
            ),
            CompareCondition(
                FormulaOutputValue(replace(use, outputs=("日内回撤",)), "日内回撤"),
                Comparison("ge", ConstantValue(0.03), None),
            ),
        ),
    )
    for high, price, expected in (("10.20", "9.89", (True,)), ("10.19", "9.8", (False,)), ("10.20", "9.90", (False,))):
        assert (
            _conditions(
                snapshot,
                replace(inputs, current=replace(inputs.current, high=D(high), last=D(price))),
                (condition,),
            )
            == expected
        )


def test_position_dependencies_and_context_validation(tmp_path):
    db = WorkbenchDatabase.initialize(tmp_path / "db", components=ALL_SCHEMA_COMPONENTS)
    library = FormulaService(db, ReferencesView())
    intraday, _ = prepared("high-drawdown", "日内回撤")
    intraday_deps = dependencies(select(intraday.definition, intraday.use))
    assert not intraday_deps.position_fields and not intraday_deps.minimum_bars
    with db.read() as tx:
        library.validate_use(tx, intraday.use, "candidate")
        library.validate_use(tx, intraday.use, "position")
    for key, output in (
        ("high-drawdown", "自买入回撤"),
        ("high-drawdown", "日内高点浮盈"),
    ):
        snapshot, _ = prepared(key, output)
        deps = dependencies(select(snapshot.definition, snapshot.use))
        assert deps.position_fields and not deps.minimum_bars
        with db.read() as tx:
            library.validate_use(tx, snapshot.use, "position")
            with pytest.raises(Rejected, match="候选不能使用持仓字段"):
                library.validate_use(tx, snapshot.use, "candidate")


@pytest.mark.parametrize("close,expected", [(10, 0), (11, 1)])
def test_ma_breakout_signal_boundaries(close, expected):
    snapshot, inputs = prepared("below-ma", "突破")
    bars = (*inputs.history.bars[:-1], replace(inputs.history.bars[-1], close=D(close)))
    assert (
        next(iter(evaluate(snapshot, replace(inputs, history=replace(inputs.history, bars=bars))).values())) == expected
    )


@pytest.mark.parametrize("period,expected", [(2, 1), (5, 0), (10, 0)])
def test_ma_breakout_uses_selected_period(period, expected):
    snapshot, inputs = prepared("below-ma", "突破")
    snapshot = replace(snapshot, use=replace(snapshot.use, parameters={"N": ConstantValue(float(period))}))
    bars = (
        *inputs.history.bars[:-2],
        replace(inputs.history.bars[-2], close=D(6)),
        replace(inputs.history.bars[-1], close=D(8)),
    )
    assert dependencies(select(snapshot.definition, snapshot.use)).minimum_bars == period + 1
    assert (
        next(iter(evaluate(snapshot, replace(inputs, history=replace(inputs.history, bars=bars))).values())) == expected
    )


@pytest.mark.parametrize("volume,expected", [(19999, False), (20000, True), (20001, True)])
def test_volume_surge_is_turnover_surge_with_workflow_threshold(volume, expected):
    snapshot, inputs = prepared("turnover-range", "放量倍数")
    assert snapshot.use.parameters == {"N": ConstantValue(5)}
    bars = (*inputs.history.bars[:-1], replace(inputs.history.bars[-1], volume_shares=D(volume)))
    inputs = replace(inputs, history=replace(inputs.history, bars=bars))
    assert _conditions(
        snapshot,
        inputs,
        (
            CompareCondition(
                FormulaOutputValue(snapshot.use, snapshot.use.outputs[0]),
                Comparison("ge", ConstantValue(2), None),
            ),
        ),
    ) == (expected,)


@pytest.mark.parametrize("high,expected", [(12, True), (13, False)])
def test_60_day_high_is_zero_drawdown_including_current_high(high, expected):
    snapshot, inputs = prepared("drawdown-from-n-high", "回撤")
    snapshot = replace(snapshot, use=replace(snapshot.use, parameters={"N": ConstantValue(60)}))
    bars = (*inputs.history.bars[:-1], replace(inputs.history.bars[-1], high=D(high)))
    inputs = replace(inputs, history=replace(inputs.history, bars=bars))
    assert _conditions(
        snapshot,
        inputs,
        (
            CompareCondition(
                FormulaOutputValue(snapshot.use, snapshot.use.outputs[0]),
                Comparison("le", ConstantValue(0), None),
            ),
        ),
    ) == (expected,)


def test_ma_signal_only_fires_on_cross_and_volume_needs_nonzero_average():
    snapshot, inputs = prepared("below-ma", "突破")
    bars = (*inputs.history.bars[:-2], replace(inputs.history.bars[-2], close=D(11)), inputs.history.bars[-1])
    assert next(iter(evaluate(snapshot, replace(inputs, history=replace(inputs.history, bars=bars))).values())) == 0
    snapshot, inputs = prepared("turnover-range", "放量倍数")
    bars = tuple(replace(b, volume_shares=D(0)) for b in inputs.history.bars)
    with pytest.raises(Rejected) as caught:
        evaluate(snapshot, replace(inputs, history=replace(inputs.history, bars=bars)))
    assert caught.value.problem.code == "division_by_zero"


@pytest.mark.parametrize(
    "key,output,owner,field",
    [
        ("vwap-deviation", "均价", "current", "volume_shares"),
        ("high-drawdown", "日内回撤", "current", "high"),
        ("limit-status", "距涨停", "facts", "upper_limit"),
    ],
)
def test_missing_current_fields_are_not_zero(key, output, owner, field):
    snapshot, inputs = prepared(key, output)
    with pytest.raises(Rejected, match="缺失"):
        if owner == "facts":
            evaluate(snapshot, replace(inputs, facts=replace(inputs.facts, **{field: None})))
        else:
            evaluate(snapshot, replace(inputs, current=replace(inputs.current, **{field: None})))


def test_zero_volume_flat_prices_and_signal_boundaries():
    snapshot, inputs = prepared("vwap-deviation", "偏离")
    assert next(iter(evaluate(snapshot, inputs).values())) == 0
    with pytest.raises(Rejected) as caught:
        evaluate(snapshot, replace(inputs, current=replace(inputs.current, volume_shares=D(0))))
    assert caught.value.problem.code == "division_by_zero"
    snapshot, inputs = prepared("limit-status", "距涨停")
    assert next(
        iter(evaluate(snapshot, replace(inputs, current=replace(inputs.current, last=D("10.95")))).values())
    ) == pytest.approx(0.005)
    assert next(
        iter(evaluate(snapshot, replace(inputs, current=replace(inputs.current, last=D("10.94")))).values())
    ) == pytest.approx(0.006)
    for key, output, expected in (("rsi", "RSI", 50), ("boll-position", "位置", None)):
        snapshot, inputs = prepared(key, output)
        inputs = replace(
            inputs, history=replace(inputs.history, bars=tuple(replace(b, close=D(10)) for b in inputs.history.bars))
        )
        if expected is None:
            with pytest.raises(Rejected) as caught:
                evaluate(snapshot, inputs)
            assert caught.value.problem.code == "division_by_zero"
        else:
            assert next(iter(evaluate(snapshot, inputs).values())) == expected


@pytest.mark.parametrize(
    "name,allowed",
    [
        ("ST样本", False),
        ("*ST样本", False),
        ("SST样本", False),
        ("S*ST样本", False),
        ("国华退", False),
        ("普通股", True),
    ],
)
def test_name_filter_excludes_st_and_delisting_without_outputs(name, allowed):
    snapshot, inputs = prepared("exclude-st", None)
    assert snapshot.definition.outputs == ()
    facts = replace(inputs.facts, security=replace(SECURITY, name=name))
    assert matches(snapshot, replace(inputs, facts=facts)) is allowed


def test_name_filter_reports_missing_name_instead_of_excluding():
    snapshot, inputs = prepared("exclude-st", None)
    with pytest.raises(Rejected) as caught:
        matches(snapshot, replace(inputs, facts=replace(inputs.facts, security=SECURITY)))
    assert (caught.value.problem.code, caught.value.problem.field) == ("missing_input", "name")


@pytest.mark.parametrize(
    "code,changes,allowed",
    [
        ("688001", {}, False),
        ("688001", {"STAR": 0}, True),
        ("300001", {}, True),
        ("301001", {"GEM": 1}, False),
        ("600001", {}, True),
        ("600001", {"MAIN": 1}, False),
        ("000001", {"MAIN": 1}, False),
    ],
)
def test_board_filter_uses_security_code_without_outputs_or_market_reads(code, changes, allowed):
    snapshot, _ = prepared("exclude-board", None)
    assert snapshot.definition.outputs == ()
    snapshot = replace(
        snapshot,
        use=replace(
            snapshot.use,
            parameters={**snapshot.use.parameters, **{k: ConstantValue(float(v)) for k, v in changes.items()}},
        ),
    )
    security = replace(SECURITY, market="SH" if code.startswith("6") else "SZ", code=code)
    assert matches(snapshot, FormulaInputs(security, None, None, None)) is allowed


def test_board_workflow_filter_returns_checks_without_storing_outputs():
    snapshot, _ = prepared("exclude-board", None)
    service = Mock(spec=WorkflowService, clock=Mock(), formulas=Mock())
    service.clock.now.return_value = NOW
    service.formulas.dependencies.side_effect = lambda definition, use: dependencies(select(definition, use))
    service.formulas.matches.side_effect = matches
    service.market = Mock(spec_set=MarketData)
    service.market.cached_name.return_value = None
    rows = tuple(
        Member(security, (), (), None, None, None, None)
        for security in (SECURITY, replace(SECURITY, market="SH", code="688001"))
    )
    config = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "满足",
                ConditionGroup(
                    "all",
                    (CompareCondition(FormulaOutputValue(snapshot.use, None), Comparison("eq", ConstantValue(1.0))),),
                ),
            ),
        ),
        match_mode="exclusive",
    )
    cache = RoundCache()
    for _ in range(2):
        evidence = Evidence(NOW + timedelta(minutes=1))
        routed = calculate_route(
            service, "node", config, rows, {dump(snapshot.use): snapshot}, cache, evidence, 5, lambda: None
        )
        assert routed.skipped == ()
        (kept,) = routed.by_port["rule-1"]
        (excluded,) = routed.by_port["other"]
        assert kept.problem is excluded.problem is None
        assert (kept.evaluations[0].status, excluded.evaluations[0].status) == ("matched", "not_matched")
        assert evidence.stamps == {}
    assert service.formulas.matches.call_count == 2
    service.formulas.evaluate.assert_not_called()
    service.market.quote_many.assert_not_called()
    service.market.facts_many.assert_not_called()
    service.market.history.assert_not_called()


def test_standard_functions_and_constant_capital_semantics():
    assert next(iter(evaluate(*expression("结果:STD(C,3);")).values())) == pytest.approx(sqrt(4 / 3))
    with pytest.raises(Rejected, match="至少需要 2"):
        evaluate(*expression("结果:STD(C,1);"))
    snapshot, inputs = prepared("turnover-range", "前期均值")
    assert next(iter(evaluate(snapshot, inputs).values())) == pytest.approx(0.001)
    assert next(
        iter(evaluate(snapshot, replace(inputs, facts=replace(inputs.facts, circulating_shares=D(20000000)))).values())
    ) == pytest.approx(0.0005)
    with pytest.raises(Rejected):
        evaluate(snapshot, replace(inputs, facts=replace(inputs.facts, circulating_shares=None)))
    snapshot, inputs = expression("结果:CODELIKE('00')+NAMELIKE('ST')+NAMEINCLUDE('退');")
    facts = SecurityFacts(replace(SECURITY, name="普通退"), STAMP, True, False, False)
    assert next(iter(evaluate(snapshot, replace(inputs, facts=facts)).values())) == 2


@pytest.mark.parametrize(
    "text", ["SOURCE('a')", "PREVCLOSE", "当前成交量", "NAMELIKE(ST)", "CODELIKE('')", "NAMEINCLUDE('a','b')"]
)
def test_custom_fields_and_invalid_text_calls_are_rejected(text):
    with pytest.raises(Rejected):
        evaluate(*expression(f"结果:{text};"))


def test_selected_output_only_requires_its_own_dependencies():
    snapshot, _ = prepared("open-auction", "开盘涨幅")
    deps = dependencies(select(snapshot.definition, snapshot.use))
    assert set(deps.current_fields) == {"open", "previous_close"} and not deps.fact_fields and not deps.minimum_bars
    snapshot, _ = prepared("exclude-st", None)
    assert dependencies(select(snapshot.definition, snapshot.use)).fact_fields == ("name",)
    snapshot, _ = prepared("turnover-range", "实时换手")
    assert dependencies(select(snapshot.definition, snapshot.use)).minimum_bars == 0
    snapshot, _ = prepared("turnover-range", "放量倍数")
    deps = dependencies(select(snapshot.definition, snapshot.use))
    assert not deps.fact_fields and not deps.current_fields and deps.minimum_bars == 6
    snapshot, _ = prepared("below-ma", "突破")
    deps = dependencies(select(snapshot.definition, snapshot.use))
    assert not deps.current_fields and deps.minimum_bars == 6
    snapshot, _ = prepared("below-ma", "均线")
    deps = dependencies(select(snapshot.definition, snapshot.use))
    assert not deps.current_fields and deps.minimum_bars == 5
    snapshot, _ = prepared("limit-status", "距涨停")
    deps = dependencies(select(snapshot.definition, snapshot.use))
    assert (
        deps.event_days == 0
        and deps.minimum_bars == 0
        and set(deps.current_fields) == {"last", "previous_close"}
        and set(deps.fact_fields) == {"upper_limit"}
    )
    snapshot, _ = prepared("limit-status", "封单额")
    deps = dependencies(select(snapshot.definition, snapshot.use))
    assert deps.event_days == 1 and not deps.history_fields and not deps.needs_sealed


@pytest.mark.parametrize("key,output,financial", [("exclude-st", None, False), ("turnover-range", "前期均值", True)])
def test_workflow_collects_selected_name_or_capital_dependencies(key, output, financial):
    snapshot, inputs = prepared(key, output)
    service = Mock(spec=WorkflowService, clock=Mock(), formulas=Mock())
    service.clock.now.return_value = NOW
    service.formulas.dependencies.side_effect = lambda d, u: dependencies(select(d, u))
    service.formulas.evaluate.side_effect = evaluate
    service.formulas.matches.side_effect = matches
    service.market = Mock(spec_set=MarketData)
    configure_batches(service.market)
    service.market.history.return_value = inputs.history
    service.market.facts.return_value = inputs.facts
    member = Member(SECURITY, (), (), None, None, None, None)
    cond = (
        CompareCondition(FormulaOutputValue(snapshot.use, None), Comparison("eq", ConstantValue(1), None))
        if output is None
        else CompareCondition(FormulaOutputValue(snapshot.use, output), Comparison("ge", ConstantValue(0), None))
    )
    config = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "满足",
                ConditionGroup("all", (cond,)),
            ),
        ),
        match_mode="exclusive",
    )
    evidence = Evidence(NOW + timedelta(minutes=1))
    routed = calculate_route(
        service, "node", config, (member,), {dump(snapshot.use): snapshot}, RoundCache(), evidence, 5, lambda: None
    )
    assert routed.skipped == () and routed.by_port["other"] == ()
    (result_member,) = routed.by_port["rule-1"]
    assert result_member.problem is None and result_member.evaluations[0].status == "matched"
    service.market.quote.assert_not_called()
    if financial:
        measurement = result_member.evaluations[0].condition.items[0].measurement
        assert measurement is not None and measurement.left_value == pytest.approx(0.001)
        service.market.facts.assert_called_once_with(SECURITY, evidence.deadline, financial=True)
        assert snapshot.use.inputs is not None
        service.market.history.assert_called_once_with(
            SECURITY, snapshot.use.inputs.to_market_spec(6), NOW, evidence.deadline
        )
    else:
        service.market.facts.assert_called_once_with(SECURITY, evidence.deadline)
        service.market.history.assert_not_called()


def test_trial_collects_capital_and_reports_financial_evidence():
    from tradedag.workflow.trial import run_batch_trial

    snapshot, inputs = prepared("range", "总市值")
    market = Mock(spec_set=MarketData)
    configure_batches(market)
    market.facts.return_value = inputs.facts
    market.quote.return_value = inputs.current
    clock = Mock()
    clock.now.return_value = NOW
    formulas = Mock(evaluate=evaluate, dependencies=lambda d, u: dependencies(select(d, u)))
    outcome = run_batch_trial(
        formulas,
        None,
        market,
        Mock(),
        clock,
        mode="security",
        securities=(SECURITY,),
        definition=snapshot.definition,
        use=snapshot.use,
    )
    (item,) = outcome.items
    assert item.status == "ok"
    assert item.outputs == pytest.approx({"总市值": 240_000_000})
    assert inputs.facts.finance_stamp in outcome.stamps
    market.facts.assert_called_once_with(SECURITY, NOW + timedelta(seconds=60), financial=True)
    market.history.assert_not_called()


def test_initialization_installs_builtins_and_reopen_preserves_edits_and_snapshots(tmp_path):
    db = replace(WorkbenchDatabase.initialize(tmp_path / "db", components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    library = FormulaService(db, ReferencesView())
    assert len(library.list_formulas()) == len(CATALOG)
    assert all(definition.builtin for definition in BUILTIN_FORMULAS)
    for definition in BUILTIN_FORMULAS:
        assert library.get_formula(definition.formula_id) == definition
    with pytest.raises(Rejected) as blocked_edit:
        library.save_formula(replace(CATALOG["rsi"], text="RSI:50;"))
    assert blocked_edit.value.problem.code == "blocked"
    with pytest.raises(Rejected) as blocked_archive:
        library.archive(CATALOG["rsi"].formula_id)
    assert blocked_archive.value.problem.code == "blocked"
    changed = library.save_formula(
        replace(CATALOG["rsi"], formula_id="custom-rsi", text="RSI:50;", archived=True, builtin=False)
    ).definition
    use = FormulaUse(changed.formula_id, ("RSI",), {"N": ConstantValue(6)}, None)
    with db.write() as tx:
        old = library.snapshot(tx, "old-run", use)
    reopened = FormulaService(WorkbenchDatabase.open(db.directory, components=ALL_SCHEMA_COMPONENTS), ReferencesView())
    assert reopened.get_formula(changed.formula_id) == changed
    assert reopened.get_snapshot(old.snapshot_id).definition == changed
    assert len(reopened.list_formulas()) == len(CATALOG) + 1


def test_turnover_auction_output_uses_auction_and_capital_without_history():
    snapshot, inputs = prepared("turnover-range", "竞价换手率")
    deps = dependencies(select(snapshot.definition, snapshot.use))
    assert deps.minimum_bars == 0
    assert set(deps.current_fields) == {"auction_amount", "open"}
    assert deps.fact_fields == ("circulating_shares",)
    assert evaluate(snapshot, replace(inputs, history=None)) == pytest.approx({"竞价换手率": 0.001})

    with pytest.raises(Rejected) as missing_amount:
        evaluate(snapshot, replace(inputs, history=None, current=replace(inputs.current, auction_amount=None)))
    assert missing_amount.value.problem.code == "missing_input"

    with pytest.raises(Rejected) as zero_price:
        evaluate(snapshot, replace(inputs, history=None, current=replace(inputs.current, open=D(0))))
    assert zero_price.value.problem.code == "division_by_zero"
