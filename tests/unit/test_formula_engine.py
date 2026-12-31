from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal

import pytest
from tradedag_sdk.data import Bar, History, InputSpec, Quote, SecurityFacts, Stamp

from tradedag.formula.builtins import BUILTIN_FORMULAS
from tradedag.formula.engine import evaluate, matches
from tradedag.formula.models import (
    ConstantValue,
    Definition,
    FormulaInputs,
    FormulaSnapshot,
    FormulaUse,
    KlineInput,
    Output,
    Parameter,
)
from tradedag.formula.validation import dependencies, enrich_definition, inspect_expression, select, validate_definition
from tradedag.kernel.types import Problem, Rejected, Security

SECURITY = Security("SZ", "000001")
NOW = datetime(2026, 11, 20, 8, tzinfo=UTC)
STAMP = Stamp("bars", NOW, None, NOW.date(), "固定输入")
CATALOG = {d.formula_id: d for d in BUILTIN_FORMULAS}


def _kline_for(
    definition: Definition,
    output: str | None,
    count: int,
    period: Literal["day", "1m", "5m", "15m", "30m", "60m"] = "1m",
) -> KlineInput | None:
    try:
        enriched = enrich_definition(definition)
    except Rejected:
        return KlineInput(period, "none", False, None)
    if output is not None:
        matched = next((o.input_requirement for o in enriched.outputs if o.name == output), None)
        req = matched or enriched.input_requirement
    else:
        req = enriched.input_requirement
    if req.mode == "none":
        return None
    return KlineInput(period, "none", False, count if req.uses_recursive_window else None)


def fixture(definition: Definition, output: str | None, count: int, close: int = 12, volume: int = 30000):
    spec = InputSpec("1m", "none", False, count)
    starts = [
        datetime(2026, 11, day, 1, 30, tzinfo=UTC) + timedelta(minutes=i + (90 if i >= 120 else 0))
        for day in (18, 19, 20)
        for i in range(240)
    ][-count:]
    prices = [10] * (count - 1) + [close]
    bars = tuple(
        Bar(
            starts[i],
            starts[i] + timedelta(minutes=1),
            True,
            Decimal(10),
            Decimal(12 if definition.formula_id == "builtin-kdj" or i == count - 1 else 11),
            Decimal(8),
            Decimal(price),
            Decimal(volume if i == count - 1 else 10000),
            Decimal((volume if i == count - 1 else 10000) * price),
        )
        for i, price in enumerate(prices)
    )
    use = FormulaUse(
        definition.formula_id,
        (output,) if output is not None else (),
        {p.name: ConstantValue(p.default) for p in definition.parameters},
        _kline_for(definition, output, count),
    )
    return FormulaSnapshot("snap", "run", definition, use), FormulaInputs(
        SECURITY, History(SECURITY, spec, STAMP, bars), None, None
    )


@pytest.mark.parametrize("text", ["", "中间量:=1;", "允许:1;", "1; 0;"])
def test_filter_only_formula_requires_a_single_final_expression(text):
    with pytest.raises(Rejected):
        validate_definition(Definition("filter", "仅筛选", text, (), ()))


def test_filter_only_formula_rejects_non_signal_results_and_named_selection():
    definition = Definition("filter", "仅筛选", "C;", (), ())
    snapshot, inputs = fixture(definition, None, 3)
    with pytest.raises(Rejected, match="必须为 0 或 1") as caught:
        matches(snapshot, inputs)
    assert caught.value.problem.output is None
    with pytest.raises(Rejected, match="不能选择输出"):
        select(definition, replace(snapshot.use, outputs=("允许",)))

    named = replace(definition, outputs=(Output("现值", "number"),))
    with pytest.raises(Rejected, match="至少一个"):
        select(named, snapshot.use)
    assert evaluate(*fixture(named, "现值", 3)) == {"现值": 12}


@pytest.mark.parametrize(("output", "expected"), [("快线", 10.4), ("慢线", 10.1), ("金叉", 1)])
def test_sample_cross_from_equal(output, expected):
    definition = Definition(
        "cross-test",
        "均线交叉测试",
        "快线:MA(C,5);\n慢线:MA(C,20);\n金叉:CROSS(快线,慢线);",
        (),
        (Output("快线", "number"), Output("慢线", "number"), Output("金叉", "signal")),
    )
    snapshot, inputs = fixture(definition, output, 21)
    value = evaluate(snapshot, inputs)[output]
    if output == "金叉":
        assert value == expected
        assert next(iter(evaluate(*fixture(definition, output, 21, close=10)).values())) == 0
    else:
        assert value == pytest.approx(expected, abs=1e-12, rel=0)


@pytest.mark.parametrize(("output", "expected"), [("DIF", 56 / 351), ("DEA", 56 / 1755), ("柱值", 448 / 1755)])
def test_macd_last_step_after_constant_seed(output, expected):
    assert next(iter(evaluate(*fixture(CATALOG["builtin-macd-cross"], output, 500)).values())) == pytest.approx(
        expected, abs=1e-12, rel=0
    )


@pytest.mark.parametrize(("output", "expected"), [("K", 175 / 3), ("D", 475 / 9), ("J", 625 / 9)])
def test_kdj_selected_branch_and_seed(output, expected):
    snapshot, inputs = fixture(CATALOG["builtin-kdj"], output, 500, close=11)
    assert next(iter(evaluate(snapshot, inputs).values())) == pytest.approx(expected, abs=1e-12, rel=0)
    assert inputs.history
    flat = tuple(replace(bar, high=Decimal(10), low=Decimal(10), close=Decimal(10)) for bar in inputs.history.bars)
    assert next(iter(evaluate(snapshot, replace(inputs, history=replace(inputs.history, bars=flat))).values())) == 50


@pytest.mark.parametrize(("volume", "expected"), [(30000, 1), (20000, 0)])
def test_breakout_excludes_last_bar(volume, expected):
    assert (
        next(iter(evaluate(*fixture(CATALOG["builtin-volume-breakout"], "放量突破", 21, volume=volume)).values()))
        == expected
    )


def expression(text, count=3):
    from tradedag.formula.models import Output

    definition = Definition("f", "试算", text, (), (Output("结果", "number"),))
    return fixture(definition, "结果", count, volume=125)


@pytest.mark.parametrize(
    ("code", "field", "expected"),
    [(3, "previous_close", 10), (4, "open", 10.1), (6, "low", 9.8), (7, "last", 10.5), (14, "change_rate", 0.05)],
)
def test_dynainfo_selects_current_quote_without_history(code, field, expected):
    snap, inputs = expression(f"结果:dynainfo({code});")
    quote = Quote(
        SECURITY,
        STAMP,
        None,
        None,
        None,
        None,
        (),
        (),
        None,
        high=None,
        volume_shares=None,
        amount=None,
        low=None,
        problems=(),
    )
    quote = replace(quote, **{field: Decimal(str(expected))})
    deps = dependencies(select(snap.definition, snap.use))
    assert (deps.history_fields, deps.current_fields, deps.position_fields, deps.minimum_bars) == ((), (field,), (), 0)
    assert next(iter(evaluate(snap, replace(inputs, history=None, current=quote)).values())) == expected


@pytest.mark.parametrize(("rate", "expected"), [(Decimal("-0.05"), -0.05), (Decimal(0), 0), (Decimal("0.05"), 0.05)])
def test_dynainfo_change_is_a_ratio(rate, expected):
    snap, inputs = expression("结果:DYNAINFO(14);")
    quote = Quote(
        SECURITY,
        STAMP,
        None,
        None,
        None,
        rate,
        (),
        (),
        None,
        high=None,
        volume_shares=None,
        amount=None,
        low=None,
        problems=(),
    )
    assert next(iter(evaluate(snap, replace(inputs, history=None, current=quote)).values())) == expected


@pytest.mark.parametrize(("code", "field"), [(7, "last")])
@pytest.mark.parametrize("missing", [None, Decimal("NaN")])
def test_dynainfo_missing_field_rejects_instead_of_falling_back(code, field, missing):
    snap, inputs = expression(f"结果:IF(1,1,DYNAINFO({code}));")
    quote = Quote(
        SECURITY,
        STAMP,
        Decimal(11),
        Decimal(10),
        Decimal(9),
        Decimal(20),
        (),
        (),
        None,
        high=None,
        volume_shares=None,
        amount=None,
        low=None,
        problems=(),
    )
    quote = replace(quote, **{field: missing})
    with pytest.raises(Rejected) as caught:
        evaluate(snap, replace(inputs, current=quote))
    problem = caught.value.problem
    assert (problem.code, problem.field, problem.function) == ("missing_input", field, f"DYNAINFO({code})")
    assert (problem.subject, problem.formula_id, problem.output, problem.line, problem.column) == (
        SECURITY,
        "f",
        "结果",
        1,
        11,
    )


def test_dynainfo_requires_quote_of_selected_security():
    snap, inputs = expression("结果:DYNAINFO(7);")
    with pytest.raises(Rejected) as caught:
        evaluate(snap, replace(inputs, current=None))
    assert caught.value.problem.code == "missing_input"


@pytest.mark.parametrize(
    "text",
    [
        "结果:涨停价;",
        "结果:DYNAINFO(7)+涨停价;",
        "结果:IF(1,1,涨停价);",
        "结果:IF(1,1,1/0+涨停价);",
        "结果:CONST(MA(C,3))+涨停价;",
    ],
)
def test_quote_read_failure_precedes_other_missing_dependencies(text: str) -> None:
    snapshot, inputs = expression(text)
    problem = Problem("read_failed", "涨停来源读取失败", subject=SECURITY, field="upper_limit")
    facts = SecurityFacts(SECURITY, STAMP, True, False, False, problems=(problem,))
    with pytest.raises(Rejected) as caught:
        evaluate(snapshot, replace(inputs, facts=facts, history=None))
    failure = caught.value.problem
    assert (failure.code, failure.field, failure.function) == ("read_failed", "upper_limit", "涨停价")
    assert failure.column == text.index("涨停价") + 1


def test_unselected_output_does_not_consume_quote_failure() -> None:
    definition = Definition(
        "f",
        "试算",
        "涨停:涨停价;结果:DYNAINFO(7);",
        (),
        (Output("涨停", "number"), Output("结果", "number")),
    )
    snapshot, inputs = fixture(definition, "结果", 3)
    quote = Quote(
        SECURITY,
        STAMP,
        Decimal(11),
        None,
        None,
        None,
        (),
        (),
        None,
        problems=(),
        high=None,
        volume_shares=None,
        amount=None,
        low=None,
    )
    facts = SecurityFacts(
        SECURITY,
        STAMP,
        True,
        False,
        False,
        problems=(Problem("read_failed", "涨停来源读取失败", subject=SECURITY, field="upper_limit"),),
    )
    assert next(iter(evaluate(snapshot, replace(inputs, current=quote, facts=facts)).values())) == 11


def test_dynainfo_parameter_fixes_dependency_for_each_use():
    definition = Definition(
        "f",
        "试算",
        "结果:DYNAINFO(N);",
        (Parameter("N", "integer", 3, 1, 14),),
        (Output("结果", "number"),),
    )
    snap, inputs = fixture(definition, "结果", 3)
    quote = Quote(
        SECURITY,
        STAMP,
        Decimal(12),
        None,
        Decimal(10),
        None,
        (),
        (),
        None,
        low=Decimal(9),
        high=None,
        volume_shares=None,
        amount=None,
        problems=(),
    )
    for code, field, expected in [(3, "previous_close", 10), (6, "low", 9), (7, "last", 12)]:
        use = replace(snap.use, parameters={"N": ConstantValue(float(code))})
        assert dependencies(select(definition, use)).current_fields == (field,)
        assert (
            next(iter(evaluate(replace(snap, definition=definition, use=use), replace(inputs, current=quote)).values()))
            == expected
        )
    with pytest.raises(Rejected) as caught:
        select(definition, replace(snap.use, parameters={"N": ConstantValue(9.0)}))
    assert caught.value.problem.code == "unsupported"


@pytest.mark.parametrize(
    ("value", "code"),
    [
        ("DYNAINFO()", "invalid"),
        ("DYNAINFO(3,4)", "invalid"),
        ("DYNAINFO(3.5)", "invalid"),
        ("DYNAINFO(C)", "invalid"),
        ("DYNAINFO(DYNAINFO(3))", "invalid"),
        ("DYNAINFO(9)", "unsupported"),
        ("SUM(DYNAINFO(6),0)", "invalid"),
        ("BARSCOUNT(DYNAINFO(6))", "invalid"),
        ("LONGCROSS(C,DYNAINFO(6),2)", "invalid"),
        ("MA(DYNAINFO(7),2)", "invalid"),
    ],
)
def test_dynainfo_rejects_unsupported_codes_and_historical_use(value, code):
    snap, _ = expression(f"结果:{value};")
    with pytest.raises(Rejected) as caught:
        select(snap.definition, snap.use)
    assert caught.value.problem.code == code


def test_dynainfo_combines_with_explicit_history_last_value():
    snap, inputs = expression("结果:DYNAINFO(7)-CONST(C);")
    quote = Quote(
        SECURITY,
        STAMP,
        Decimal(13),
        None,
        None,
        None,
        (),
        (),
        None,
        high=None,
        volume_shares=None,
        amount=None,
        low=None,
        problems=(),
    )
    assert next(iter(evaluate(snap, replace(inputs, current=quote)).values())) == 1


def test_const_fixes_last_value_and_preserves_missing_input():
    snap, inputs = expression("结果:REF(DYNAINFO(7),1);")
    with pytest.raises(Rejected):
        select(snap.definition, snap.use)
    snap, inputs = expression("结果:CONST(MA(C,3))+DYNAINFO(7);")
    quote = Quote(
        SECURITY,
        STAMP,
        Decimal(13),
        None,
        None,
        None,
        (),
        (),
        None,
        high=None,
        volume_shares=None,
        amount=None,
        low=None,
        problems=(),
    )
    assert dependencies(select(snap.definition, snap.use)).minimum_bars == 3
    assert next(iter(evaluate(snap, replace(inputs, current=quote)).values())) == pytest.approx(13 + 32 / 3)
    bars = (*inputs.history.bars[:-1], replace(inputs.history.bars[-1], close=None))
    with pytest.raises(Rejected) as caught:
        evaluate(snap, replace(inputs, current=quote, history=replace(inputs.history, bars=bars)))
    assert caught.value.problem.code == "missing_input"
    assert next(iter(evaluate(*expression("结果:CONST(5);")).values())) == 5
    assert next(iter(evaluate(*expression("结果:REF(CONST(C),1);")).values())) == 12
    assert next(iter(evaluate(*expression("结果:C/CONST(C);")).values())) == 1
    with pytest.raises(Rejected):
        evaluate(*expression("结果:CONST(DYNAINFO(7));"))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("{单位} 成交量:=VOL; 结果:成交量;", 1.25),
        ("结果:SUM(O,3)+COUNT(C>=OPEN,3)-ABS(-2);", 31),
        ("结果:MAX(HIGH,LOW)-MIN(CLOSE,OPEN);", 2),
        ("结果:NOT(0) AND (0 OR AMOUNT<>1);", 1),
        ("结果:REF(C,0) / CONST(C);", 1),
        ("结果:IF(1,3,1/0);", 3),
        ("结果:IF(0,3,1/0);", None),
        ("结果:REF(C,3);", None),
        ("结果:EMA(C,2); 错误:=MA(C,0);", None),
        ("结果:1; 错误:=REF(DYNAINFO(7),1);", None),
        ("中间:=1; 中间+2", 3),
    ],
)
def test_expression_contract(text, expected):
    snap, inputs = expression(text)
    if expected is None:
        with pytest.raises(Rejected) as error:
            evaluate(snap, inputs)
        assert error.value.problem.line == 1
        assert error.value.problem.formula_id == "f"
    else:
        assert next(iter(evaluate(snap, inputs).values())) == expected


@pytest.mark.parametrize("function", ["EMA(C,3)", "SMA(C,4,2)"])
def test_recurrence_seeds_at_first_valid_and_never_reseeds(function):
    snap, inputs = expression("结果:" + function + ";", 4)
    assert inputs.history

    def with_close(values):
        bars = tuple(replace(bar, close=value) for bar, value in zip(inputs.history.bars, values, strict=True))
        return replace(inputs, history=replace(inputs.history, bars=bars))

    assert next(iter(evaluate(snap, with_close([None, None, Decimal(8), Decimal(12)])).values())) == 10
    with pytest.raises(Rejected) as error:
        evaluate(snap, with_close([Decimal(8), None, Decimal(12), Decimal(12)]))
    assert error.value.problem.code == "missing_input"
    with pytest.raises(Rejected) as error:
        evaluate(snap, replace(inputs, history=replace(inputs.history, bars=inputs.history.bars[1:])))
    assert error.value.problem.code == "warmup_short"


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("结果:IF(1,3,1/0+C);", "missing_input"),
        ("结果:0 AND C;", "missing_input"),
        ("结果:1e308*2;", "overflow"),
        ("结果:3/(1-1);", "division_by_zero"),
    ],
)
def test_runtime_failure_is_not_false_and_locates_subject(text, code):
    snap, inputs = expression(text)
    assert inputs.history
    bars = (*inputs.history.bars[:-1], replace(inputs.history.bars[-1], close=None))
    with pytest.raises(Rejected) as caught:
        evaluate(snap, replace(inputs, history=replace(inputs.history, bars=bars)))
    problem = caught.value.problem
    assert (problem.code, problem.subject, problem.formula_id, problem.output) == (code, SECURITY, "f", "结果")
    assert problem.line == 1 and problem.column and problem.function


@pytest.mark.parametrize(
    "text",
    [
        "结果:REF(C,C);",
        "结果:SMA(C,3,4);",
        "结果:1;\n非法:=BACKSET(C,1);",
        "结果:1;DRAWTEXT(1,2,3);",
        "结果:C#WEEK;",
        "结果:MA(持仓成本价,2);",
        "结果:MA(C,1.5);",
        "结果:C;{",
        "结果:;",
    ],
)
def test_invalid_syntax_or_type_rejects_whole_definition(text):
    with pytest.raises(Rejected) as caught:
        evaluate(*expression(text))
    assert caught.value.problem.code in {"invalid", "unsupported"}
    assert caught.value.problem.line and caught.value.problem.column


def test_last_value_and_position_context_preserve_unit_identity():
    from tradedag.formula.models import PositionContext
    from tradedag.kernel.types import PositionKey

    snap, inputs = expression("结果:持仓成本价+持有交易日数+CONST(MA(C,3));")
    for unit, cost, days, expected in [("a", 9, 3, 68 / 3), ("b", 11, 2, 71 / 3)]:
        key = PositionKey(unit, SECURITY)
        position = PositionContext(key, Decimal(cost), NOW.date(), days, None)
        assert next(iter(evaluate(snap, replace(inputs, subject=key, position=position)).values())) == pytest.approx(
            expected, abs=1e-12, rel=0
        )


def test_unselected_outputs_need_no_market_or_position_read():
    definition = Definition(
        "f",
        "试算",
        "结果:1;其他:持仓成本价+CONST(C)+DYNAINFO(7);",
        (),
        (Output("结果", "number"), Output("其他", "number")),
    )
    snap, inputs = fixture(definition, "结果", 3)
    assert next(iter(evaluate(snap, replace(inputs, history=None)).values())) == 1


def test_signal_type_does_not_coerce_finite_nonzero_to_one():
    from tradedag.formula.models import Output

    snap, inputs = expression("结果:1.00000000001;")
    with pytest.raises(Rejected) as caught:
        evaluate(replace(snap, definition=replace(snap.definition, outputs=(Output("结果", "signal"),))), inputs)
    assert caught.value.problem.code == "invalid"


def test_finite_ref_requires_the_previous_bar_and_never_substitutes_last_valid():
    snap, inputs = expression("结果:REF(C,2);")
    assert inputs.history
    with pytest.raises(Rejected) as caught:
        evaluate(snap, replace(inputs, history=replace(inputs.history, bars=inputs.history.bars[1:])))
    assert caught.value.problem.code == "history_short"
    snap, inputs = expression("结果:CONST(C);")
    assert inputs.history
    bars = (*inputs.history.bars[:-1], replace(inputs.history.bars[-1], close=None))
    with pytest.raises(Rejected) as caught:
        evaluate(snap, replace(inputs, history=replace(inputs.history, bars=bars)))
    assert caught.value.problem.code == "missing_input"


@pytest.mark.parametrize(
    ("text", "expected", "minimum"),
    [
        ("结果:SUM(C,0);", 42, 4),
        ("结果:SUM(V,0);", 301.25, 4),
        ("结果:SUM(C,2);", 22, 2),
        ("结果:REF(SUM(C,0),1);", 30, 4),
        ("结果:BARSCOUNT(C);", 4, 4),
        ("结果:REF(BARSCOUNT(C),1);", 3, 4),
        ("结果:SUM(MA(C,2),0);", 31, 4),
        ("结果:BARSCOUNT(MA(C,2));", 3, 4),
        ("结果:REF(BARSCOUNT(MA(C,2)),2);", 1, 4),
        ("结果:REF(BARSCOUNT(MA(C,2)),3);", 0, 4),
        ("结果:BARSCOUNT(MA(C,5));", 0, 4),
        ("结果:SUM(C,BARSCOUNT(C));", 42, 4),
        ("结果:SUM(MA(C,2),BARSCOUNT(MA(C,2)));", 31, 4),
        ("结果:SUM(C,IF(C>10,2,0));", 22, 4),
        ("结果:SUM(1,BARSCOUNT(C));", 4, 4),
    ],
)
def test_sum_and_barscount_use_fixed_window_and_first_valid_value(text: str, expected: float, minimum: int) -> None:
    snapshot, inputs = expression(text, count=4)
    assert dependencies(select(snapshot.definition, snapshot.use)).minimum_bars == minimum
    assert next(iter(evaluate(snapshot, inputs).values())) == expected
    if minimum == 4:
        assert inputs.history
        with pytest.raises(Rejected) as caught:
            evaluate(snapshot, replace(inputs, history=replace(inputs.history, bars=inputs.history.bars[1:])))
        expected_code = (
            "history_short"
            if minimum == next(iter(select(snapshot.definition, snapshot.use).values())).structural_minimum
            else "warmup_short"
        )
        assert caught.value.problem.code == expected_code


def test_cumulative_functions_only_use_selected_history_window() -> None:
    for text, expected in (("SUM(C,0)", 32), ("BARSCOUNT(C)", 3)):
        snapshot, inputs = expression(f"结果:{text};", count=4)
        assert snapshot.use.inputs is not None
        kline = replace(snapshot.use.inputs, window=3)
        assert inputs.history
        snapshot = replace(snapshot, use=replace(snapshot.use, inputs=kline))
        inputs = replace(inputs, history=replace(inputs.history, spec=kline.to_market_spec(3)))
        assert next(iter(evaluate(snapshot, inputs).values())) == expected


@pytest.mark.parametrize("text", ["SUM(C,0)", "BARSCOUNT(C)", "SUM(C,BARSCOUNT(C))", "BARSCOUNT(MA(C,5))"])
@pytest.mark.parametrize("missing_index", [0, 1, 3])
def test_cumulative_functions_preserve_missing_fields(text: str, missing_index: int) -> None:
    snapshot, inputs = expression(f"结果:{text};", count=4)
    assert inputs.history
    bars = tuple(
        replace(bar, close=None) if index == missing_index else bar for index, bar in enumerate(inputs.history.bars)
    )
    with pytest.raises(Rejected) as caught:
        evaluate(snapshot, replace(inputs, history=replace(inputs.history, bars=bars)))
    assert (caught.value.problem.code, caught.value.problem.function) == ("missing_input", "C")


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("SUM(C,IF(C>10,-1,2))", "invalid"),
        ("SUM(C,IF(C>10,1.5,2))", "invalid"),
        ("SUM(C,1/0)", "division_by_zero"),
        ("SUM(C,REF(C,1))", "warmup_short"),
        ("SUM(1e308,0)", "overflow"),
        ("BARSCOUNT(C/(C-C))", "division_by_zero"),
    ],
)
def test_cumulative_functions_and_dynamic_sum_reject_invalid_values(text: str, code: str) -> None:
    with pytest.raises(Rejected) as caught:
        evaluate(*expression(f"结果:{text};"))
    assert caught.value.problem.code == code


@pytest.mark.parametrize(
    ("current", "lower", "upper", "expected"),
    [(10, 10, 12, 1), (12, 10, 12, 1), (11, 12, 10, 1), (10, 10, 10, 1), (9, 10, 12, 0), (13, 12, 10, 0)],
)
def test_between_includes_both_endpoints_in_either_order(
    current: float, lower: float, upper: float, expected: float
) -> None:
    snapshot, inputs = expression(f"结果:BETWEEN({current},{lower},{upper});")
    assert dependencies(select(snapshot.definition, snapshot.use)).minimum_bars == 0
    assert next(iter(evaluate(snapshot, replace(inputs, history=None)).values())) == expected
    assert next(iter(evaluate(*expression(f"结果:BETWEEN(C,{lower},{upper});", count=1)).values())) == float(
        min(lower, upper) <= 12 <= max(lower, upper)
    )


def test_between_compares_current_quote_without_history() -> None:
    snapshot, inputs = expression("结果:BETWEEN(DYNAINFO(7),DYNAINFO(6),DYNAINFO(5));")
    quote = Quote(
        SECURITY,
        STAMP,
        Decimal(11),
        None,
        None,
        None,
        (),
        (),
        None,
        high=Decimal(12),
        low=Decimal(10),
        volume_shares=None,
        amount=None,
        problems=(),
    )
    assert dependencies(select(snapshot.definition, snapshot.use)).current_fields == ("high", "last", "low")
    assert next(iter(evaluate(snapshot, replace(inputs, history=None, current=quote)).values())) == 1


@pytest.mark.parametrize(
    ("prices", "expected"),
    [([9, 9, 9, 12], 1), ([10, 9, 9, 12], 0), ([9, 10, 9, 12], 0), ([9, 9, 9, 10], 0), ([9, 9, 12, 12], 0)],
)
def test_longcross_requires_strictly_lower_previous_periods(prices: list[int], expected: float) -> None:
    snapshot, inputs = expression("结果:LONGCROSS(C,10,3);", count=4)
    assert inputs.history
    bars = tuple(replace(bar, close=Decimal(price)) for bar, price in zip(inputs.history.bars, prices, strict=True))
    assert dependencies(select(snapshot.definition, snapshot.use)).minimum_bars == 4
    assert (
        next(iter(evaluate(snapshot, replace(inputs, history=replace(inputs.history, bars=bars))).values())) == expected
    )


def test_longcross_tracks_both_series_and_parameter_window() -> None:
    definition = Definition(
        "f",
        "试算",
        "结果:LONGCROSS(C,MA(C,2),N);",
        (Parameter("N", "integer", 2, 1, 3),),
        (Output("结果", "number"),),
    )
    snapshot, inputs = fixture(definition, "结果", 4, volume=125)
    assert inputs.history
    bars = tuple(
        replace(bar, close=Decimal(price)) for bar, price in zip(inputs.history.bars, [10, 9, 8, 12], strict=True)
    )
    assert dependencies(select(snapshot.definition, snapshot.use)).minimum_bars == 4
    assert next(iter(evaluate(snapshot, replace(inputs, history=replace(inputs.history, bars=bars))).values())) == 1
    assert (
        dependencies(select(definition, replace(snapshot.use, parameters={"N": ConstantValue(3.0)}))).minimum_bars == 5
    )
    with pytest.raises(Rejected) as caught:
        evaluate(snapshot, replace(inputs, history=replace(inputs.history, bars=bars[1:])))
    assert caught.value.problem.code == "history_short"

    recursive_def = Definition(
        "f-rec",
        "递推",
        "结果:LONGCROSS(C,EMA(C,2),N);",
        (Parameter("N", "integer", 2, 1, 3),),
        (Output("结果", "number"),),
    )
    with pytest.raises(Rejected) as short_win:
        select(
            recursive_def,
            FormulaUse("f-rec", ("结果",), {"N": ConstantValue(3.0)}, KlineInput("1m", "none", False, 3)),
        )
    assert short_win.value.problem.parameter == "window"


@pytest.mark.parametrize("text", ["BETWEEN(C,9,13)", "LONGCROSS(C,O,2)"])
def test_new_conditions_preserve_missing_input(text: str) -> None:
    snapshot, inputs = expression(f"结果:{text};")
    assert inputs.history
    bars = (*inputs.history.bars[:-1], replace(inputs.history.bars[-1], close=None))
    with pytest.raises(Rejected) as caught:
        evaluate(snapshot, replace(inputs, history=replace(inputs.history, bars=bars)))
    assert caught.value.problem.code == "missing_input"


@pytest.mark.parametrize(
    "text",
    [
        "SUM(C)",
        "BARSCOUNT()",
        "BARSCOUNT(C,2)",
        "BETWEEN(C,2)",
        "LONGCROSS(C,O)",
        "LONGCROSS(C,O,0)",
        "LONGCROSS(C,O,1.5)",
        "LONGCROSS(C,O,C)",
        "HOD(C)",
        "HOD(C,-1)",
        "HOD(C,1.5)",
        "HOD(DYNAINFO(7),5)",
        "LOD(C)",
        "LOD(C,-1)",
        "LOD(C,1.5)",
        "LOD(DYNAINFO(7),5)",
    ],
)
def test_new_functions_validate_arity_and_longcross_period(text: str) -> None:
    snapshot, _ = expression(f"结果:{text};")
    with pytest.raises(Rejected) as caught:
        select(snapshot.definition, snapshot.use)
    assert caught.value.problem.code == "invalid"


def test_multiple_outputs_match_individual_evaluation():
    snapshot, inputs = fixture(CATALOG["builtin-macd-cross"], "DIF", 500)
    names = ("DIF", "DEA", "柱值")
    expected = {name: evaluate(*fixture(snapshot.definition, name, 500))[name] for name in names}
    original = snapshot.use
    use = FormulaUse(original.formula_id, names, original.parameters, original.inputs)
    assert evaluate(replace(snapshot, use=use), inputs) == pytest.approx(expected)
    assert dependencies(select(snapshot.definition, use)).minimum_bars == 500


@pytest.mark.parametrize("outputs", [(), ("DIF", "DIF"), ("DIF", "不存在")])
def test_multiple_outputs_reject_empty_duplicate_or_missing_names(outputs):
    snapshot, inputs = fixture(CATALOG["builtin-macd-cross"], "DIF", 500)
    use = FormulaUse(snapshot.use.formula_id, outputs, snapshot.use.parameters, snapshot.use.inputs)
    with pytest.raises(Rejected) as caught:
        evaluate(replace(snapshot, use=use), inputs)
    assert caught.value.problem.code == "invalid"


def test_multiple_outputs_only_require_selected_dependencies_and_locate_failures():
    definition = Definition(
        "multi",
        "多输出",
        "正常:1;失败:1/0;行情:DYNAINFO(7);持仓:持仓成本价;信号:2;",
        (),
        tuple(
            Output(name, "signal" if name == "信号" else "number") for name in ("正常", "失败", "行情", "持仓", "信号")
        ),
    )
    use = FormulaUse("multi", ("正常",), {}, None)
    snap = FormulaSnapshot("snap", "run", definition, use)
    inputs = FormulaInputs(SECURITY, None, None, None)
    assert evaluate(snap, inputs) == {"正常": 1}
    assert dependencies(select(definition, use)).current_fields == ()
    for name, code in [("失败", "division_by_zero"), ("行情", "missing_input"), ("信号", "invalid")]:
        with pytest.raises(Rejected) as caught:
            evaluate(replace(snap, use=replace(use, outputs=("正常", name))), inputs)
        assert (caught.value.problem.code, caught.value.problem.output, caught.value.problem.subject) == (
            code,
            name,
            SECURITY,
        )
    selected = replace(use, outputs=("行情", "持仓"))
    dep = dependencies(select(definition, selected))
    assert dep.current_fields == ("last",) and dep.position_fields == ("cost_price",)


def test_multiple_outputs_do_not_hide_common_read_failure_behind_short_history():
    definition = Definition(
        "multi", "多输出", "历史:MA(C,5);实时:DYNAINFO(7);", (), (Output("历史", "number"), Output("实时", "number"))
    )
    snapshot, inputs = fixture(definition, "历史", 5)
    use = FormulaUse("multi", ("历史", "实时"), {}, snapshot.use.inputs)
    history = replace(inputs.history, bars=())
    quote = Quote(
        SECURITY,
        STAMP,
        None,
        None,
        None,
        None,
        (),
        (),
        None,
        problems=(Problem("read_failed", "来源失败", field="last"),),
        high=None,
        volume_shares=None,
        amount=None,
        low=None,
    )
    with pytest.raises(Rejected) as caught:
        evaluate(replace(snapshot, use=use), replace(inputs, history=history, current=quote))
    assert (caught.value.problem.code, caught.value.problem.output) == ("read_failed", "实时")


@pytest.mark.parametrize(
    ("text", "params", "outputs", "expected_constant"),
    [
        ("1 > 0", (), (), True),
        ("值:1 + 2;", (), ("值",), True),
        ("值:N + 1;", (Parameter("N", "integer", 5, 1, 10),), ("值",), True),
        ("值:CLOSE;", (), ("值",), False),
        ("值:DYNAINFO(7);", (), ("值",), False),
        ("值:持有交易日数;", (), ("值",), False),
        ("值:CAPITAL;", (), ("值",), False),
        ("CODELIKE('60')", (), (), False),
        ("NOT(NAMELIKE('ST'))", (), (), False),
        ("值:BARSCOUNT(1);", (), ("值",), False),
    ],
)
def test_dependencies_distinguishes_constant_only_from_data_backed_formulas(
    text: str,
    params: tuple[Parameter, ...],
    outputs: tuple[str, ...],
    expected_constant: bool,
) -> None:
    definition = Definition(
        "const-check",
        "常量识别",
        text,
        params,
        tuple(Output(name, "number") for name in outputs),
    )
    enriched = enrich_definition(definition)
    req = enriched.input_requirement
    use = FormulaUse(
        "const-check",
        outputs,
        {p.name: ConstantValue(p.default) for p in params},
        None if req.mode == "none" else KlineInput("day", "none", False, 5 if req.uses_recursive_window else None),
    )
    assert dependencies(select(definition, use)).constant_only is expected_constant


def test_dependencies_reports_constant_outputs_per_selected_output() -> None:
    definition = Definition(
        "mixed-const",
        "混合输出",
        "A:C;B:1;D:2+3;",
        (),
        (Output("A", "number"), Output("B", "number"), Output("D", "number")),
    )
    use = FormulaUse("mixed-const", ("A", "B", "D"), {}, KlineInput("day", "none", False, None))
    deps = dependencies(select(definition, use))
    assert deps.constant_only is False
    assert deps.constant_outputs == ("B", "D")


def test_kline_input_distinguishes_no_history_fixed_window_and_recursive_formulas() -> None:
    n_change = CATALOG["builtin-n-day-change"]
    assert n_change.input_requirement.mode == "kline"
    assert n_change.input_requirement.uses_recursive_window is False
    use_n6 = FormulaUse("builtin-n-day-change", ("涨幅",), {"N": ConstantValue(6)}, KlineInput("day", "none", False))
    assert dependencies(select(n_change, use_n6)).minimum_bars == 7
    use_n150 = FormulaUse(
        "builtin-n-day-change", ("涨幅",), {"N": ConstantValue(150)}, KlineInput("day", "none", False)
    )
    assert dependencies(select(n_change, use_n150)).minimum_bars == 151
    with pytest.raises(Rejected) as bad_fixed:
        select(
            n_change,
            FormulaUse(
                "builtin-n-day-change", ("涨幅",), {"N": ConstantValue(6)}, KlineInput("day", "none", False, 120)
            ),
        )
    assert bad_fixed.value.problem.parameter == "window"

    macd = CATALOG["builtin-macd-cross"]
    assert macd.input_requirement.uses_recursive_window is True
    with pytest.raises(Rejected) as missing_win:
        select(
            macd,
            FormulaUse(
                "builtin-macd-cross",
                ("DIF",),
                {p.name: ConstantValue(p.default) for p in macd.parameters},
                KlineInput("day", "none", False, None),
            ),
        )
    assert missing_win.value.problem.parameter == "window"

    open_auc = CATALOG["builtin-open-auction"]
    assert open_auc.input_requirement.mode == "none"
    assert open_auc.input_requirement.uses_recursive_window is False
    assert dependencies(select(open_auc, FormulaUse("builtin-open-auction", ("开盘涨幅",), {}, None))).minimum_bars == 0
    with pytest.raises(Rejected) as extra_inputs:
        select(open_auc, FormulaUse("builtin-open-auction", ("开盘涨幅",), {}, KlineInput("day", "none", False)))
    assert extra_inputs.value.problem.field == "inputs"

    assert inspect_expression("DYNAINFO(7) > 10").mode == "none"
    fixed_expr = inspect_expression("C / REF(C, 6) - 1")
    assert fixed_expr.mode == "kline" and fixed_expr.uses_recursive_window is False and fixed_expr.minimum_bars == 7
    rec_expr = inspect_expression("EMA(C, 12)")
    assert rec_expr.mode == "kline" and rec_expr.uses_recursive_window is True


def test_hod_and_lod_rank_values_support_zero_period_and_nesting() -> None:
    hod_snap, inputs = expression("结果:HOD(C,4);", count=4)
    lod_snap, _ = expression("结果:LOD(C,4);", count=4)
    assert inputs.history
    bars = tuple(
        replace(bar, close=Decimal(price)) for bar, price in zip(inputs.history.bars, [10, 20, 20, 30], strict=True)
    )
    assert evaluate(hod_snap, replace(inputs, history=replace(inputs.history, bars=bars)))["结果"] == 1.0
    assert evaluate(lod_snap, replace(inputs, history=replace(inputs.history, bars=bars)))["结果"] == 4.0

    tied_bars = tuple(
        replace(bar, close=Decimal(price)) for bar, price in zip(inputs.history.bars, [30, 20, 10, 20], strict=True)
    )
    assert evaluate(hod_snap, replace(inputs, history=replace(inputs.history, bars=tied_bars)))["结果"] == 3.0
    assert evaluate(lod_snap, replace(inputs, history=replace(inputs.history, bars=tied_bars)))["结果"] == 3.0

    zero_snap, zero_inputs = expression("结果:LOD(MA(C,2),0);", count=4)
    assert zero_inputs.history
    assert dependencies(select(zero_snap.definition, zero_snap.use)).minimum_bars == 4
    zero_bars = tuple(
        replace(bar, close=Decimal(price))
        for bar, price in zip(zero_inputs.history.bars, [10, 30, 10, 20], strict=True)
    )
    assert (
        evaluate(zero_snap, replace(zero_inputs, history=replace(zero_inputs.history, bars=zero_bars)))["结果"] == 1.0
    )

    nested, nested_inputs = expression("内层:=LOD(C,3);结果:LOD(内层,2);", count=4)
    assert nested_inputs.history
    assert dependencies(select(nested.definition, nested.use)).minimum_bars == 4
    nested_bars = tuple(
        replace(bar, close=Decimal(price))
        for bar, price in zip(nested_inputs.history.bars, [10, 30, 20, 35], strict=True)
    )
    nested_out = evaluate(nested, replace(nested_inputs, history=replace(nested_inputs.history, bars=nested_bars)))
    assert nested_out["结果"] == 2.0
