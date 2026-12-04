"""
验证内置通达信公式的数值口径、依赖采集及初始化写库；不连接外部服务。
"""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from math import sqrt
from unittest.mock import Mock

import pytest

from contracts.common import PositionKey, Rejected
from contracts.data import InputSpec, MarketData, Quote, SecurityFacts
from contracts.formulas import FormulaInputs, FormulaSnapshot, FormulaUse, PositionContext
from contracts.workflows import Comparison, Condition, FilterNode, FormulaCondition, Member
from factors.engine import evaluate
from factors.samples import SAMPLES
from factors.service import FormulaService, initialize_tables
from factors.validation import dependencies, select, validate_definition
from management.workbench_forms import Preset, Trial
from scheduler.calculation import Evidence, calculate
from scheduler.collections import evaluate_conditions
from scheduler.commands import WorkflowCommands
from scheduler.store import dump
from storage.workbench import WorkbenchDatabase
from tests.market_fake import configure_batches
from tests.test_workbench_formula_engine import NOW, SECURITY, STAMP, expression, fixture
from tests.test_workbench_formula_store import ReferencesView

CATALOG = {d.formula_id.removeprefix("builtin-"): d for d in SAMPLES}


def prepared(key: str, output: str):
    definition = CATALOG[key]
    snapshot, inputs = fixture(definition, output, 100, volume=40000)
    history = replace(inputs.history, bars=tuple(replace(b, high=D(12)) for b in inputs.history.bars))
    quote = Quote(
        SECURITY, STAMP, D(12), D(10), D(10), D(20), D(11), D(9), (), (), None, D(15), D(200000), D(2400000), None, ()
    )
    facts = SecurityFacts(SECURITY, STAMP, "普通股", True, False, False, D(10000000), D(20000000), STAMP)
    if key.startswith("position-"):
        subject = PositionKey("unit", SECURITY)
        inputs = replace(inputs, subject=subject, position=PositionContext(subject, D(10), NOW.date(), 3, D(20)))
    return snapshot, replace(inputs, history=history, current=quote, facts=facts)


@pytest.mark.parametrize("definition", CATALOG.values(), ids=lambda d: d.formula_id)
def test_every_builtin_output_compiles_and_evaluates(definition):
    validate_definition(definition)
    for output in definition.outputs:
        evaluate(*prepared(definition.formula_id.removeprefix("builtin-"), output.name))


@pytest.mark.parametrize(
    "key,output,expected",
    [
        ("exclude-board", "允许", 1),
        ("exclude-st", "允许", 1),
        ("range", "总市值", 2.4),
        ("range", "流通市值", 1.2),
        ("range", "涨幅", 20),
        ("not-limit-up", "距涨停", -10),
        ("vwap-deviation", "均价", 12),
        ("min-amount", "成交额", 0.024),
        ("turnover-range", "实时换手", 2),
        ("turnover-range", "末根换手", 0.4),
        ("turnover-range", "前期均值", 0.1),
        ("turnover-surge", "倍数", 4),
        ("previous-volume-ratio", "量比", 1),
        ("n-day-change", "涨幅", 20),
        ("drawdown-from-n-high", "回撤", 0),
        ("ma-bull", "多头", 1),
        ("macd-cross", "DIF", 56 / 351),
        ("macd-cross", "金叉", 1),
        ("kdj", "K", 200 / 3),
        ("kdj", "金叉", 1),
        ("rsi", "RSI", 100),
        ("boll-position", "位置", (1.9 + 2 * sqrt(0.2)) / (4 * sqrt(0.2)) * 100),
        ("signal-ma-breakout", "突破", 1),
        ("position-return", "收益率", 20),
        ("position-held-days", "达标", 1),
        ("below-ma", "低于", 0),
        ("intraday-drawdown", "回撤", 20),
        ("position-intraday-drawdown", "高点浮盈", 50),
    ],
)
def test_numeric_units_and_indicators(key, output, expected):
    assert next(iter(evaluate(*prepared(key, output)).values())) == pytest.approx(expected)


def _conditions(
    snapshot: FormulaSnapshot, inputs: FormulaInputs, conditions: tuple[Condition, ...]
) -> tuple[bool, ...]:
    member = Member(inputs.subject, (), {snapshot.snapshot_id: evaluate(snapshot, inputs)}, (), None, None, None, None)
    config = FilterNode("filter", conditions, "all")
    return evaluate_conditions(config, (member,), {dump(snapshot.use): snapshot})[0].conditions


@pytest.mark.parametrize(
    "value,expected",
    [(-3, (True, False)), (-2.99, (False, False)), (5, (False, True)), (4.99, (False, False))],
)
def test_position_return_workflow_thresholds_include_equality(value, expected):
    snapshot, inputs = prepared("position-return", "收益率")
    inputs = replace(inputs, history=None, position=replace(inputs.position, return_pct=D(str(value))))
    assert (
        _conditions(
            snapshot,
            inputs,
            (
                FormulaCondition(
                    snapshot.use, {name: Comparison("le", -3, None) for name in snapshot.use.outputs}, "all"
                ),
                FormulaCondition(
                    snapshot.use, {name: Comparison("ge", 5, None) for name in snapshot.use.outputs}, "all"
                ),
            ),
        )
        == expected
    )
    with pytest.raises(Rejected):
        evaluate(snapshot, replace(inputs, subject=SECURITY, position=None))
    with pytest.raises(Rejected):
        evaluate(snapshot, replace(inputs, position=replace(inputs.position, position=PositionKey("other", SECURITY))))


def test_held_days_use_position_without_quote_and_missing_days_are_not_zero():
    snapshot, inputs = prepared("position-held-days", "达标")
    inputs = replace(inputs, history=None, current=None)
    for days, expected in ((0, 0), (2, 0), (3, 1)):
        assert (
            next(iter(evaluate(snapshot, replace(inputs, position=replace(inputs.position, held_days=days))).values()))
            == expected
        )
    with pytest.raises(Rejected):
        evaluate(snapshot, replace(inputs, position=replace(inputs.position, held_days=None)))


def test_below_ma_requires_strict_price_gap():
    snapshot, inputs = prepared("below-ma", "低于")
    snapshot = replace(snapshot, use=replace(snapshot.use, parameters={**snapshot.use.parameters, "BUFFER": 1}))
    inputs = replace(
        inputs, history=replace(inputs.history, bars=tuple(replace(b, close=D(12)) for b in inputs.history.bars))
    )
    for price, expected in (("11.88", 0), ("11.87", 1)):
        assert (
            next(iter(evaluate(snapshot, replace(inputs, current=replace(inputs.current, last=D(price)))).values()))
            == expected
        )
    # 比较实际现价和选定窗口末根均线，不把已完成 K 线收盘当作现价。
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
                FormulaCondition(
                    snapshot.use, {name: Comparison("ge", -25, None) for name in snapshot.use.outputs}, "all"
                ),
                FormulaCondition(
                    snapshot.use, {name: Comparison("lt", -25, None) for name in snapshot.use.outputs}, "all"
                ),
            ),
        )
        == expected
    )


@pytest.mark.parametrize("price,expected", [("14", (True, True)), ("14.01", (True, False)), ("13.99", (False, True))])
def test_intraday_drawdown_workflow_can_limit_or_trigger_at_threshold(price, expected):
    snapshot, inputs = prepared("intraday-drawdown", "回撤")
    inputs = replace(inputs, current=replace(inputs.current, high=D(16), last=D(price)))
    assert (
        _conditions(
            snapshot,
            inputs,
            (
                FormulaCondition(
                    snapshot.use, {name: Comparison("le", 12.5, None) for name in snapshot.use.outputs}, "all"
                ),
                FormulaCondition(
                    snapshot.use, {name: Comparison("ge", 12.5, None) for name in snapshot.use.outputs}, "all"
                ),
            ),
        )
        == expected
    )


def test_position_intraday_drawdown_includes_peak_profit_gate():
    snapshot, inputs = prepared("position-intraday-drawdown", "达标")
    for high, price, expected in (("10.20", "9.89", 1), ("10.19", "9.8", 0), ("10.20", "9.90", 0)):
        assert (
            next(
                iter(
                    evaluate(
                        snapshot, replace(inputs, current=replace(inputs.current, high=D(high), last=D(price)))
                    ).values()
                )
            )
            == expected
        )


def test_position_dependencies_and_context_validation(tmp_path):
    db = WorkbenchDatabase.initialize(tmp_path / "db", initialize_tables)
    library = FormulaService(db, ReferencesView())
    for key, output in (
        ("position-return", "收益率"),
        ("position-held-days", "达标"),
        ("position-intraday-drawdown", "达标"),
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
    snapshot, inputs = prepared("signal-ma-breakout", "突破")
    bars = (*inputs.history.bars[:-1], replace(inputs.history.bars[-1], close=D(close)))
    assert (
        next(iter(evaluate(snapshot, replace(inputs, history=replace(inputs.history, bars=bars))).values())) == expected
    )


@pytest.mark.parametrize("period,expected", [(2, 1), (5, 0), (10, 0)])
def test_ma_breakout_uses_selected_period(period, expected):
    snapshot, inputs = prepared("signal-ma-breakout", "突破")
    snapshot = replace(snapshot, use=replace(snapshot.use, parameters={"N": period}))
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
    snapshot, inputs = prepared("turnover-surge", "倍数")
    assert snapshot.use.parameters == {"N": 5}
    bars = (*inputs.history.bars[:-1], replace(inputs.history.bars[-1], volume_shares=D(volume)))
    inputs = replace(inputs, history=replace(inputs.history, bars=bars))
    assert _conditions(
        snapshot,
        inputs,
        (FormulaCondition(snapshot.use, {name: Comparison("ge", 2, None) for name in snapshot.use.outputs}, "all"),),
    ) == (expected,)


@pytest.mark.parametrize("high,expected", [(12, True), (13, False)])
def test_60_day_high_is_zero_drawdown_including_current_high(high, expected):
    snapshot, inputs = prepared("drawdown-from-n-high", "回撤")
    snapshot = replace(snapshot, use=replace(snapshot.use, parameters={"N": 60}))
    bars = (*inputs.history.bars[:-1], replace(inputs.history.bars[-1], high=D(high)))
    inputs = replace(inputs, history=replace(inputs.history, bars=bars))
    assert _conditions(
        snapshot,
        inputs,
        (FormulaCondition(snapshot.use, {name: Comparison("le", 0, None) for name in snapshot.use.outputs}, "all"),),
    ) == (expected,)


def test_ma_signal_only_fires_on_cross_and_volume_needs_nonzero_average():
    snapshot, inputs = prepared("signal-ma-breakout", "突破")
    bars = (*inputs.history.bars[:-2], replace(inputs.history.bars[-2], close=D(11)), inputs.history.bars[-1])
    assert next(iter(evaluate(snapshot, replace(inputs, history=replace(inputs.history, bars=bars))).values())) == 0
    snapshot, inputs = prepared("turnover-surge", "倍数")
    bars = tuple(replace(b, volume_shares=D(0)) for b in inputs.history.bars)
    with pytest.raises(Rejected) as caught:
        evaluate(snapshot, replace(inputs, history=replace(inputs.history, bars=bars)))
    assert caught.value.problem.code == "division_by_zero"


@pytest.mark.parametrize(
    "key,output,field",
    [
        ("min-amount", "成交额", "amount"),
        ("vwap-deviation", "均价", "volume_shares"),
        ("intraday-drawdown", "回撤", "high"),
        ("not-limit-up", "距涨停", "upper_limit"),
    ],
)
def test_missing_current_fields_are_not_zero(key, output, field):
    snapshot, inputs = prepared(key, output)
    with pytest.raises(Rejected, match="缺失"):
        evaluate(snapshot, replace(inputs, current=replace(inputs.current, **{field: None})))


def test_zero_volume_flat_prices_and_signal_boundaries():
    snapshot, inputs = prepared("vwap-deviation", "偏离")
    assert next(iter(evaluate(snapshot, inputs).values())) == 0
    with pytest.raises(Rejected) as caught:
        evaluate(snapshot, replace(inputs, current=replace(inputs.current, volume_shares=D(0))))
    assert caught.value.problem.code == "division_by_zero"
    snapshot, inputs = prepared("not-limit-up", "允许")
    inputs = replace(inputs, current=replace(inputs.current, last=D("10.95")))
    assert next(iter(evaluate(snapshot, inputs).values())) == 0
    assert (
        next(iter(evaluate(snapshot, replace(inputs, current=replace(inputs.current, last=D("10.94")))).values())) == 1
    )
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
    "name,allowed", [("ST样本", 0), ("*ST样本", 0), ("SST样本", 0), ("S*ST样本", 0), ("国华退", 0), ("普通股", 1)]
)
def test_name_filters_use_literal_prefix_and_substring(name, allowed):
    snapshot, inputs = prepared("exclude-st", "允许")
    assert next(iter(evaluate(snapshot, replace(inputs, facts=replace(inputs.facts, name=name))).values())) == allowed
    with pytest.raises(Rejected) as caught:
        evaluate(snapshot, replace(inputs, facts=replace(inputs.facts, name=None)))
    assert caught.value.problem.field == "name"


@pytest.mark.parametrize("code,allowed", [("688001", 0), ("300001", 1), ("301001", 1), ("600001", 1), ("000001", 1)])
def test_board_filter_uses_security_code_without_market_reads(code, allowed):
    snapshot, inputs = prepared("exclude-board", "允许")
    security = replace(SECURITY, market="SH" if code.startswith("6") else "SZ", code=code)
    assert (
        next(
            iter(evaluate(snapshot, replace(inputs, subject=security, current=None, history=None, facts=None)).values())
        )
        == allowed
    )


def test_standard_functions_and_constant_capital_semantics():
    assert next(iter(evaluate(*expression("结果:STD(C,3);")).values())) == pytest.approx(sqrt(4 / 3))
    with pytest.raises(Rejected, match="至少需要 2"):
        evaluate(*expression("结果:STD(C,1);"))
    snapshot, inputs = prepared("turnover-range", "前期均值")
    assert next(iter(evaluate(snapshot, inputs).values())) == pytest.approx(0.1)
    assert next(
        iter(evaluate(snapshot, replace(inputs, facts=replace(inputs.facts, circulating_shares=D(20000000)))).values())
    ) == pytest.approx(0.05)
    with pytest.raises(Rejected):
        evaluate(snapshot, replace(inputs, facts=replace(inputs.facts, circulating_shares=None)))
    snapshot, inputs = expression("结果:CODELIKE('00')+NAMELIKE('ST')+NAMEINCLUDE('退');")
    facts = SecurityFacts(SECURITY, STAMP, "普通退", True, False, False)
    assert next(iter(evaluate(snapshot, replace(inputs, facts=facts)).values())) == 2


@pytest.mark.parametrize(
    "text", ["SOURCE('a')", "PREVCLOSE", "当前成交量", "NAMELIKE(ST)", "CODELIKE('')", "NAMEINCLUDE('a','b')"]
)
def test_custom_fields_and_invalid_text_calls_are_rejected(text):
    with pytest.raises(Rejected):
        evaluate(*expression(f"结果:{text};"))


def test_selected_output_only_requires_its_own_dependencies():
    snapshot, _ = prepared("range", "现价")
    deps = dependencies(select(snapshot.definition, snapshot.use))
    assert deps.current_fields == ("last",) and not deps.fact_fields and not deps.minimum_bars
    snapshot, _ = prepared("exclude-st", "允许")
    assert dependencies(select(snapshot.definition, snapshot.use)).fact_fields == ("name",)
    snapshot, _ = prepared("turnover-range", "实时换手")
    assert dependencies(select(snapshot.definition, snapshot.use)).minimum_bars == 0


@pytest.mark.parametrize("key,output,financial", [("exclude-st", "允许", False), ("turnover-range", "前期均值", True)])
def test_workflow_collects_selected_name_or_capital_dependencies(key, output, financial):
    snapshot, inputs = prepared(key, output)
    service = Mock(spec=WorkflowCommands, clock=Mock(), formulas=Mock())
    service.clock.now.return_value = NOW
    service.formulas.dependencies.side_effect = lambda d, u: dependencies(select(d, u))
    service.formulas.evaluate.side_effect = evaluate
    service.market = Mock(spec_set=MarketData)
    configure_batches(service.market)
    service.market.history.return_value = inputs.history
    service.market.facts.return_value = inputs.facts
    member = Member(SECURITY, (), {}, (), None, None, None, None)
    config = FilterNode(
        "filter",
        (FormulaCondition(snapshot.use, {name: Comparison("ge", 0, None) for name in snapshot.use.outputs}, "all"),),
        "all",
    )
    evidence = Evidence(NOW + timedelta(minutes=1))
    result = calculate(
        service, "node", config, (member,), {dump(snapshot.use): snapshot}, {}, evidence, 5, lambda: None
    )
    assert result[0].outputs[snapshot.snapshot_id] == pytest.approx({output: 0.1 if financial else 1})
    service.market.quote.assert_not_called()
    if financial:
        service.market.facts.assert_called_once_with(SECURITY, evidence.deadline, financial=True)
        service.market.history.assert_called_once_with(SECURITY, snapshot.use.inputs, NOW, evidence.deadline)
    else:
        service.market.facts.assert_called_once_with(SECURITY, evidence.deadline)
        service.market.history.assert_not_called()


def test_trial_collects_capital_and_reports_financial_evidence():
    from factors.api import trial_formula

    snapshot, inputs = prepared("range", "总市值")
    market = Mock(spec_set=MarketData)
    configure_batches(market)
    market.facts.return_value = inputs.facts
    market.quote.return_value = inputs.current
    clock = Mock()
    clock.now.return_value = NOW
    trial = Trial(definition=snapshot.definition, use=snapshot.use, subject=SECURITY)
    result = trial_formula(Mock(evaluate=evaluate), market, Mock(), clock, trial)
    assert result.outputs == pytest.approx({"总市值": 2.4})
    assert inputs.facts.finance_stamp in result.inputs
    market.facts.assert_called_once_with(SECURITY, NOW + timedelta(seconds=60), financial=True)
    market.history.assert_not_called()
    market.facts.return_value = replace(
        inputs.facts, finance_stamp=replace(STAMP, trading_date=NOW.date() - timedelta(days=1))
    )
    with pytest.raises(Rejected, match="已跨日"):
        trial_formula(Mock(evaluate=evaluate), market, Mock(), clock, trial)


def test_initialization_writes_samples_and_reopen_preserves_edits_presets_and_snapshots(tmp_path):
    db = WorkbenchDatabase.initialize(tmp_path / "db", initialize_tables)
    library = FormulaService(db, ReferencesView())
    assert len(CATALOG) == 23 and len(library.list_formulas()) == 23
    assert all(definition.formula_id.startswith("builtin-") for definition in SAMPLES)
    for definition in SAMPLES:
        assert library.get_formula(definition.formula_id) == definition
    changed = replace(CATALOG["rsi"], text="RSI:50;", archived=True)
    library.save_formula(changed, "edit")
    preset = Preset(formula_id=changed.formula_id, preset_id="six", name="六周期", parameters={"N": 6})
    library.save_preset(preset, "preset")
    use = FormulaUse(changed.formula_id, ("RSI",), {"N": 6}, InputSpec("day", "none", False, 1))
    with db.write() as tx:
        old = library.snapshot(tx, "old-run", use)
    reopened = FormulaService(WorkbenchDatabase.open(db.directory), ReferencesView())
    assert reopened.get_formula(changed.formula_id) == changed
    assert reopened.get_snapshot(old.snapshot_id).definition == changed
    assert reopened.presets(changed.formula_id) == (preset,)
    assert len(reopened.list_formulas()) == 23


@pytest.mark.parametrize("last_volume", [1, 999999])
@pytest.mark.parametrize("period,previous_volume,expected", [(1, 500, 5), (5, 500, 5), (5, 1000, 10)])
def test_previous_volume_ratio_compares_previous_bar_to_earlier_bars(last_volume, period, previous_volume, expected):
    snapshot, inputs = prepared("previous-volume-ratio", "量比")
    volumes = (100,) * period + (previous_volume, last_volume)
    use = replace(snapshot.use, parameters={"N": period}, inputs=replace(snapshot.use.inputs, window=period + 2))
    snapshot = replace(snapshot, use=use)
    bars = tuple(
        replace(bar, volume_shares=D(volume))
        for bar, volume in zip(inputs.history.bars[-len(volumes) :], volumes, strict=True)
    )
    history = replace(inputs.history, spec=use.inputs, bars=bars)
    assert dependencies(select(snapshot.definition, use)).minimum_bars == period + 2
    assert next(iter(evaluate(snapshot, replace(inputs, history=history)).values())) == expected
    with pytest.raises(Rejected) as short:
        evaluate(snapshot, replace(inputs, history=replace(history, bars=bars[1:])))
    assert short.value.problem.code == "history_short"
