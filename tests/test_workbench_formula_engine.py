from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from contracts.workbench.common import Rejected, Security
from contracts.workbench.data import Bar, History, InputSpec, Quote, Stamp
from contracts.workbench.formulas import Definition, FormulaInputs, FormulaSnapshot, FormulaUse, Output, Parameter
from factors.workbench.engine import evaluate
from factors.workbench.samples import SAMPLES
from factors.workbench.validation import select

SECURITY = Security("SZ", "000001")
NOW = datetime(2026, 11, 20, 8, tzinfo=UTC)
STAMP = Stamp("bars", NOW, None, NOW.date(), "固定输入")
CATALOG = {d.formula_id: d for d in SAMPLES}


def fixture(definition: Definition, output: str, count: int, close: int = 12, volume: int = 30000):
    spec = InputSpec("1m", "none", False, count)
    # 三个连续交易日的实际盘中分钟，不跨午休生成 K 线。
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
            None,
        )
        for i, price in enumerate(prices)
    )
    use = FormulaUse(definition.formula_id, output, {p.name: p.default for p in definition.parameters}, spec)
    return FormulaSnapshot("snap", "run", definition, use), FormulaInputs(
        SECURITY, History(SECURITY, spec, STAMP, bars), None, None
    )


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
    value = evaluate(snapshot, inputs)
    if output == "金叉":
        assert value == expected
        assert evaluate(*fixture(definition, output, 21, close=10)) == 0
    else:
        assert value == pytest.approx(expected, abs=1e-12, rel=0)


@pytest.mark.parametrize(("output", "expected"), [("DIF", 56 / 351), ("DEA", 56 / 1755), ("柱值", 448 / 1755)])
def test_macd_last_step_after_constant_seed(output, expected):
    assert evaluate(*fixture(CATALOG["builtin-macd-cross"], output, 500)) == pytest.approx(expected, abs=1e-12, rel=0)


@pytest.mark.parametrize(("output", "expected"), [("K", 175 / 3), ("D", 475 / 9), ("J", 625 / 9)])
def test_kdj_selected_branch_and_seed(output, expected):
    snapshot, inputs = fixture(CATALOG["builtin-kdj"], output, 500, close=11)
    assert evaluate(snapshot, inputs) == pytest.approx(expected, abs=1e-12, rel=0)
    assert inputs.history
    flat = tuple(replace(bar, high=Decimal(10), low=Decimal(10), close=Decimal(10)) for bar in inputs.history.bars)
    assert evaluate(snapshot, replace(inputs, history=replace(inputs.history, bars=flat))) == 50


@pytest.mark.parametrize(("volume", "expected"), [(30000, 1), (20000, 0)])
def test_breakout_excludes_last_bar(volume, expected):
    assert evaluate(*fixture(CATALOG["builtin-volume-breakout"], "放量突破", 21, volume=volume)) == expected


def expression(text, count=3):
    from contracts.workbench.formulas import Output

    definition = Definition("f", "试算", text, (), (Output("结果", "number"),))
    return fixture(definition, "结果", count, volume=125)


@pytest.mark.parametrize(
    ("code", "field", "expected"),
    [(3, "previous_close", 10), (4, "open", 10.1), (7, "last", 10.5), (14, "change_pct", 0.05)],
)
def test_dynainfo_selects_current_quote_without_history(code, field, expected):
    snap, inputs = expression(f"结果:dynainfo({code});")
    quote = Quote(SECURITY, STAMP, None, None, None, None, None, None, (), (), None)
    quote = replace(quote, **{field: Decimal(5) if code == 14 else Decimal(str(expected))})
    deps = select(snap.definition, snap.use).deps
    assert (deps.history_fields, deps.current_fields, deps.position_fields, deps.minimum_bars) == ((), (field,), (), 0)
    assert evaluate(snap, replace(inputs, history=None, current=quote)) == expected


@pytest.mark.parametrize(("pct", "expected"), [(Decimal(-5), -0.05), (Decimal(0), 0), (Decimal(5), 0.05)])
def test_dynainfo_change_is_a_ratio(pct, expected):
    snap, inputs = expression("结果:DYNAINFO(14);")
    quote = Quote(SECURITY, STAMP, None, None, None, pct, None, None, (), (), None)
    assert evaluate(snap, replace(inputs, history=None, current=quote)) == expected


@pytest.mark.parametrize(("code", "field"), [(3, "previous_close"), (4, "open"), (7, "last"), (14, "change_pct")])
@pytest.mark.parametrize("missing", [None, Decimal("NaN")])
def test_dynainfo_missing_field_rejects_instead_of_falling_back(code, field, missing):
    snap, inputs = expression(f"结果:IF(1,1,DYNAINFO({code}));")
    quote = Quote(SECURITY, STAMP, Decimal(11), Decimal(10), Decimal(9), Decimal(20), None, None, (), (), None)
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
    other = Quote(Security("SH", "600000"), STAMP, Decimal(11), None, None, None, None, None, (), (), None)
    for quote in (None, other):
        with pytest.raises(Rejected) as caught:
            evaluate(snap, replace(inputs, current=quote))
        assert caught.value.problem.code == "missing_input"


def test_dynainfo_parameter_fixes_dependency_for_each_use():
    snap, inputs = expression("结果:DYNAINFO(N);")
    definition = replace(snap.definition, parameters=(Parameter("N", "integer", 3, 1, 14),))
    quote = Quote(SECURITY, STAMP, Decimal(12), None, Decimal(10), None, None, None, (), (), None)
    for code, field, expected in [(3, "previous_close", 10), (7, "last", 12)]:
        use = replace(snap.use, parameters={"N": code})
        assert select(definition, use).deps.current_fields == (field,)
        assert evaluate(replace(snap, definition=definition, use=use), replace(inputs, current=quote)) == expected
    with pytest.raises(Rejected) as caught:
        select(definition, replace(snap.use, parameters={"N": 6}))
    assert caught.value.problem.code == "unsupported"


@pytest.mark.parametrize(
    ("value", "code"),
    [
        ("DYNAINFO()", "invalid"),
        ("DYNAINFO(3,4)", "invalid"),
        ("DYNAINFO(3.5)", "invalid"),
        ("DYNAINFO(C)", "invalid"),
        ("DYNAINFO(DYNAINFO(3))", "invalid"),
        ("DYNAINFO(6)", "unsupported"),
        ("MA(DYNAINFO(7),2)", "invalid"),
        ("DYNAINFO(7)+C", "invalid"),
    ],
)
def test_dynainfo_rejects_unsupported_codes_and_historical_use(value, code):
    snap, _ = expression(f"结果:{value};")
    with pytest.raises(Rejected) as caught:
        select(snap.definition, snap.use)
    assert caught.value.problem.code == code


def test_dynainfo_combines_with_explicit_history_last_value():
    snap, inputs = expression("结果:DYNAINFO(7)-LAST_VALUE(C);")
    quote = Quote(SECURITY, STAMP, Decimal(13), None, None, None, None, None, (), (), None)
    assert evaluate(snap, replace(inputs, current=quote)) == 1


def test_const_fixes_last_value_and_preserves_missing_input():
    snap, inputs = expression("结果:REF(CONST(C),1)+DYNAINFO(7);")
    # REF 返回序列，当前快照仍不允许隐式广播。
    with pytest.raises(Rejected):
        select(snap.definition, snap.use)
    snap, inputs = expression("结果:CONST(MA(C,3))+DYNAINFO(7);")
    quote = Quote(SECURITY, STAMP, Decimal(13), None, None, None, None, None, (), (), None)
    assert select(snap.definition, snap.use).deps.minimum_bars == 3
    assert evaluate(snap, replace(inputs, current=quote)) == pytest.approx(13 + 32 / 3)
    bars = (*inputs.history.bars[:-1], replace(inputs.history.bars[-1], close=None))
    with pytest.raises(Rejected) as caught:
        evaluate(snap, replace(inputs, current=quote, history=replace(inputs.history, bars=bars)))
    assert caught.value.problem.code == "missing_input"
    assert evaluate(*expression("结果:CONST(5);")) == 5
    assert evaluate(*expression("结果:REF(CONST(C),1);")) == 12
    assert evaluate(*expression("结果:C/CONST(C);")) == 1
    with pytest.raises(Rejected):
        evaluate(*expression("结果:CONST(DYNAINFO(7));"))


@pytest.mark.parametrize("name", ["当前最新价", "当日实际开盘价", "有效昨收", "当日涨跌幅"])
def test_chinese_quote_names_are_no_longer_builtin(name):
    snap, _ = expression(f"结果:{name};")
    with pytest.raises(Rejected) as caught:
        select(snap.definition, snap.use)
    assert caught.value.problem.code == "unsupported"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("{单位} 成交量:=VOL; 结果:成交量;", 1.25),
        ("结果:SUM(O,3)+COUNT(C>=OPEN,3)-ABS(-2);", 31),
        ("结果:MAX(HIGH,LOW)-MIN(CLOSE,OPEN);", 2),
        ("结果:NOT(0) AND (0 OR AMOUNT<>1);", 1),
        ("结果:REF(C,0) / LAST_VALUE(C);", None),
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
        assert evaluate(snap, inputs) == expected


@pytest.mark.parametrize("function", ["EMA(C,3)", "SMA(C,4,2)"])
def test_recurrence_seeds_at_first_valid_and_never_reseeds(function):
    snap, inputs = expression("结果:" + function + ";", 4)
    assert inputs.history

    def with_close(values):
        bars = tuple(replace(bar, close=value) for bar, value in zip(inputs.history.bars, values, strict=True))
        return replace(inputs, history=replace(inputs.history, bars=bars))

    assert evaluate(snap, with_close([None, None, Decimal(8), Decimal(12)])) == 10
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
    from contracts.workbench.common import PositionKey
    from contracts.workbench.formulas import PositionContext

    snap, inputs = expression("结果:持仓成本价+持有交易日数+LAST_VALUE(MA(C,3));")
    for unit, cost, days, expected in [("a", 9, 3, 68 / 3), ("b", 11, 2, 71 / 3)]:
        key = PositionKey(unit, SECURITY)
        position = PositionContext(key, Decimal(cost), NOW.date(), days, None)
        assert evaluate(snap, replace(inputs, subject=key, position=position)) == pytest.approx(
            expected, abs=1e-12, rel=0
        )
    with pytest.raises(Rejected):
        evaluate(snap, replace(inputs, subject=PositionKey("other", SECURITY), position=position))


def test_unselected_outputs_need_no_market_or_position_read():
    from contracts.workbench.formulas import Output

    snap, inputs = expression("结果:1;其他:持仓成本价+LAST_VALUE(C)+DYNAINFO(7);")
    definition = replace(snap.definition, outputs=(*snap.definition.outputs, Output("其他", "number")))
    assert evaluate(replace(snap, definition=definition), replace(inputs, history=None)) == 1


def test_signal_type_does_not_coerce_finite_nonzero_to_one():
    from contracts.workbench.formulas import Output

    snap, inputs = expression("结果:1.00000000001;")
    with pytest.raises(Rejected) as caught:
        evaluate(replace(snap, definition=replace(snap.definition, outputs=(Output("结果", "signal"),))), inputs)
    assert caught.value.problem.code == "invalid"


def test_kdj_last_rsv_before_smoothing():
    from contracts.workbench.formulas import Output

    # 单独揭示中间量，原库样例不改名、不增加输出。
    original = CATALOG["builtin-kdj"]
    draft = replace(original, text=original.text + "\n原始:RSV;", outputs=(*original.outputs, Output("原始", "number")))
    assert evaluate(*fixture(draft, "原始", 500, close=11)) == 75


def test_finite_ref_requires_the_previous_bar_and_never_substitutes_last_valid():
    snap, inputs = expression("结果:REF(C,2);")
    assert inputs.history
    with pytest.raises(Rejected) as caught:
        evaluate(snap, replace(inputs, history=replace(inputs.history, bars=inputs.history.bars[1:])))
    assert caught.value.problem.code == "history_short"
    snap, inputs = expression("结果:LAST_VALUE(C);")
    assert inputs.history
    bars = (*inputs.history.bars[:-1], replace(inputs.history.bars[-1], close=None))
    with pytest.raises(Rejected) as caught:
        evaluate(snap, replace(inputs, history=replace(inputs.history, bars=bars)))
    assert caught.value.problem.code == "missing_input"
