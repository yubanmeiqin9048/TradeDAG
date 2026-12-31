from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal as D

import pytest
from tradedag_sdk.data import Bar, History, InputSpec, Quote, SecurityFacts, Stamp

from tradedag.formula.builtins import BUILTIN_FORMULAS
from tradedag.formula.engine import evaluate, evaluate_expression, matches
from tradedag.formula.models import (
    ConstantValue,
    Definition,
    FieldRefValue,
    FormulaInputs,
    FormulaSnapshot,
    FormulaUse,
    Output,
    Parameter,
    PositionContext,
)
from tradedag.formula.validation import compile_expression, select, validate_definition
from tradedag.kernel.types import BEIJING, PositionKey, Problem, Rejected, Security

NOW = datetime(2026, 11, 20, 14, 0, tzinfo=BEIJING)
STAMP = Stamp("in-1", NOW, NOW, NOW.date(), "test")
SEC = Security("SH", "600519", "贵州茅台")
SPEC = InputSpec("day", "none", False, 10)


def _bars(closes: list[float | None]) -> History:
    bars = tuple(
        Bar(
            start=NOW - timedelta(days=len(closes) - i),
            end=NOW - timedelta(days=len(closes) - i) + timedelta(hours=1),
            open=D(str(c)) if c is not None else None,
            high=D(str(c)) if c is not None else None,
            low=D(str(c)) if c is not None else None,
            close=D(str(c)) if c is not None else None,
            volume_shares=D(10000),
            amount=D(100000),
            complete=True,
        )
        for i, c in enumerate(closes)
    )
    return History(SEC, SPEC, STAMP, bars)


def _quote(last: float = 10.0, prev: float = 10.0, *, problems: tuple[Problem, ...] = ()) -> Quote:
    rate = D(str(last)) / D(str(prev)) - 1
    return Quote(
        SEC,
        STAMP,
        D(str(last)),
        D(str(prev)),
        D(str(prev)),
        rate,
        (),
        (),
        None,
        high=D(str(last)),
        low=D(str(prev)),
        volume_shares=D(100000),
        amount=D(1000000),
        problems=problems,
    )


def test_percent_literals_and_ratio_fields_evaluate_as_ratios() -> None:
    sel = compile_expression("DYNAINFO(7) * 20%", SPEC)
    val = evaluate_expression(sel, SPEC, FormulaInputs(SEC, None, _quote(100.0), None))
    assert val == pytest.approx(20.0)

    sel_pct = compile_expression("DYNAINFO(14) >= 5%", SPEC)
    assert evaluate_expression(sel_pct, SPEC, FormulaInputs(SEC, None, _quote(10.5, 10.0), None)) == 1.0
    assert evaluate_expression(sel_pct, SPEC, FormulaInputs(SEC, None, _quote(10.4, 10.0), None)) == 0.0

    pos_key = PositionKey("u1", SEC)
    pos = PositionContext(pos_key, D(10), NOW.date(), 3, D("-0.06"))
    sel_ret = compile_expression("持仓收益率 < -5%", SPEC)
    assert evaluate_expression(sel_ret, SPEC, FormulaInputs(pos_key, None, _quote(9.4, 10.0), pos)) == 1.0


def test_auto_tail_mixes_history_and_snapshot_without_const_and_never_backfills_invalid_tail() -> None:
    sel = compile_expression("DYNAINFO(7) < MA(CLOSE, 5) * 0.97", SPEC)
    hist = _bars([10, 10, 10, 10, 10, 10, 10, 10, 10, 10])
    assert evaluate_expression(sel, SPEC, FormulaInputs(SEC, hist, _quote(9.6), None)) == 1.0
    assert evaluate_expression(sel, SPEC, FormulaInputs(SEC, hist, _quote(9.8), None)) == 0.0

    bad_tail = _bars([10, 10, 10, 10, 10, 10, 10, 10, 10, None])
    with pytest.raises(Rejected) as caught:
        evaluate_expression(sel, SPEC, FormulaInputs(SEC, bad_tail, _quote(9.6), None))
    assert caught.value.problem.code == "missing_input"

    with pytest.raises(Rejected) as broadcast_err:
        compile_expression("MA(持仓成本价, 5)", SPEC)
    assert broadcast_err.value.problem.code == "invalid"

    with pytest.raises(Rejected) as ref_err:
        compile_expression("REF(DYNAINFO(7), 1)", SPEC)
    assert ref_err.value.problem.code == "invalid"


def test_coalesce_falls_back_on_missing_input_only_and_never_masks_read_failed_or_warmup() -> None:
    sel = compile_expression("COALESCE(竞价未匹配额, DYNAINFO(3))", SPEC)
    q_missing_auction = replace(_quote(10.5, 10.0), auction_unmatched_amount=None)
    assert evaluate_expression(sel, SPEC, FormulaInputs(SEC, None, q_missing_auction, None)) == pytest.approx(10.0)

    q_read_failed = replace(
        q_missing_auction,
        problems=(Problem("read_failed", "竞价来源失败", subject=SEC, field="auction_unmatched_amount"),),
    )
    with pytest.raises(Rejected) as failed:
        evaluate_expression(sel, SPEC, FormulaInputs(SEC, None, q_read_failed, None))
    assert failed.value.problem.code == "read_failed"

    sel_var = compile_expression("COALESCE(入池价, DYNAINFO(3))", SPEC, external_variables=frozenset({"入池价"}))
    assert evaluate_expression(
        sel_var,
        SPEC,
        FormulaInputs(SEC, None, _quote(10.5, 10.0), None, variables={"入池价": Problem("missing_input", "缺失")}),
    ) == pytest.approx(10.0)


def test_trailing_unnamed_condition_works_alongside_named_outputs() -> None:
    definition = Definition(
        "f-dual",
        "均线突破兼指标",
        "均线:MA(C,N);\n偏离:DYNAINFO(7)/均线-1;\nDYNAINFO(7)>均线;",
        (Parameter("N", "integer", 5, 1, 60),),
        (Output("均线", "number"), Output("偏离", "number")),
    )
    validate_definition(definition)
    hist = _bars([10, 10, 10, 10, 10, 10, 10, 10, 10, 10])
    inputs = FormulaInputs(SEC, hist, _quote(10.5), None)

    use_num = FormulaUse("f-dual", ("均线", "偏离"), {"N": ConstantValue(5)}, SPEC)
    snap_num = FormulaSnapshot("s1", "r1", definition, use_num)
    out = evaluate(snap_num, inputs)
    assert out["均线"] == pytest.approx(10.0)
    assert out["偏离"] == pytest.approx(0.05)

    use_sig = FormulaUse("f-dual", (), {"N": ConstantValue(5)}, SPEC)
    snap_sig = FormulaSnapshot("s2", "r1", definition, use_sig)
    assert matches(snap_sig, inputs) is True
    assert matches(snap_sig, replace(inputs, current=_quote(9.5))) is False


def test_dynamic_value_spec_parameter_binding_in_formula_use() -> None:
    definition = Definition(
        "f-dev",
        "基准偏离率",
        "偏离率:DYNAINFO(7)/BASE-1;",
        (Parameter("BASE", "number", 10.0, 0.0001, 100000.0),),
        (Output("偏离率", "number"),),
    )
    use_dyn = FormulaUse(
        "f-dev",
        ("偏离率",),
        {"BASE": FieldRefValue("position", "cost_price")},
        SPEC,
    )
    plans = select(definition, use_dyn)
    assert "BASE" in plans["偏离率"].deps.dynamic_parameters
    snap = FormulaSnapshot("s-dyn", "r1", definition, use_dyn)
    out = evaluate(snap, FormulaInputs(SEC, None, _quote(12.0), None, parameter_values={"BASE": 10.0}))
    assert out["偏离率"] == pytest.approx(0.2)

    ma_def = Definition(
        "f-ma",
        "均线",
        "均线:MA(C,N);",
        (Parameter("N", "integer", 5, 1, 60),),
        (Output("均线", "number"),),
    )
    bad_use = FormulaUse("f-ma", ("均线",), {"N": FieldRefValue("market", "last")}, SPEC)
    with pytest.raises(Rejected) as err:
        select(ma_def, bad_use)
    assert err.value.problem.code == "invalid"


def test_builtin_formulas_use_ratios_and_remove_trivial_field_wrappers() -> None:
    ids = {d.formula_id for d in BUILTIN_FORMULAS}
    for removed in (
        "builtin-main-net-inflow",
        "builtin-listing-age",
        "builtin-min-amount",
        "builtin-position-return",
        "builtin-position-held-days",
        "builtin-previous-volume-ratio",
        "builtin-turnover-surge",
        "builtin-signal-ma-breakout",
        "builtin-not-limit-up",
        "builtin-seal",
        "builtin-seal-ratio",
        "builtin-intraday-drawdown",
        "builtin-position-drawdown",
        "builtin-position-intraday-drawdown",
    ):
        assert removed not in ids
    assert "builtin-below-ma" in ids
    assert "builtin-price-deviation" in ids
    assert "builtin-high-drawdown" in ids
    below_ma = next(d for d in BUILTIN_FORMULAS if d.formula_id == "builtin-below-ma")
    use = FormulaUse("builtin-below-ma", ("均线", "偏离"), {"N": ConstantValue(5)}, SPEC)
    snap = FormulaSnapshot("s-ma", "r1", below_ma, use)
    out = evaluate(snap, FormulaInputs(SEC, _bars([10] * 10), _quote(10.5), None))
    assert out["偏离"] == pytest.approx(0.05)


def test_tongdaxin_codes_and_removed_aliases() -> None:
    etf = Security("SH", "510300")
    q = replace(
        _quote(10.5, 10.0),
        auction_amount=D(123456),
    )
    f = SecurityFacts(SEC, STAMP, True, False, False, upper_limit=D(11), lower_limit=D(9))
    etf_q = replace(_quote(4.185, 4.100), security=etf, iopv=D("4.1234"))
    assert evaluate_expression(
        compile_expression("DYNAINFO(15)", SPEC), SPEC, FormulaInputs(SEC, None, q, None)
    ) == pytest.approx(123456.0)
    assert evaluate_expression(
        compile_expression("涨停价", SPEC), SPEC, FormulaInputs(SEC, None, q, None, facts=f)
    ) == pytest.approx(11.0)
    assert evaluate_expression(
        compile_expression("跌停价", SPEC), SPEC, FormulaInputs(SEC, None, q, None, facts=f)
    ) == pytest.approx(9.0)
    assert evaluate_expression(
        compile_expression("DYNAINFO(54)", SPEC), SPEC, FormulaInputs(etf, None, etf_q, None)
    ) == pytest.approx(4.1234)
    assert evaluate_expression(
        compile_expression("FINANCE(3)", SPEC), SPEC, FormulaInputs(SEC, None, None, None)
    ) == pytest.approx(1.0)
    assert evaluate_expression(
        compile_expression("FINANCE(3)", SPEC), SPEC, FormulaInputs(etf, None, None, None)
    ) == pytest.approx(7.0)
    assert evaluate_expression(
        compile_expression("FINANCE(3)", SPEC), SPEC, FormulaInputs(Security("SZ", "300750"), None, None, None)
    ) == pytest.approx(3.0)
    assert evaluate_expression(
        compile_expression("FINANCE(3)", SPEC), SPEC, FormulaInputs(Security("SH", "688001"), None, None, None)
    ) == pytest.approx(4.0)
    assert evaluate_expression(
        compile_expression("FINANCE(3)", SPEC), SPEC, FormulaInputs(Security("SH", "000300"), None, None, None)
    ) == pytest.approx(0.0)
    assert evaluate_expression(
        compile_expression("ZTPRICE(10.05, 0.1)", SPEC), SPEC, FormulaInputs(SEC, None, None, None)
    ) == pytest.approx(11.06)
    assert evaluate_expression(
        compile_expression("DTPRICE(10.05, 10%)", SPEC), SPEC, FormulaInputs(SEC, None, None, None)
    ) == pytest.approx(9.05)
    assert evaluate_expression(
        compile_expression("ZTPRICE(1.005, 0.1)", SPEC), SPEC, FormulaInputs(etf, None, None, None)
    ) == pytest.approx(1.106)
    assert evaluate_expression(
        compile_expression("DTPRICE(1.005, 0.1)", SPEC), SPEC, FormulaInputs(etf, None, None, None)
    ) == pytest.approx(0.905)
    assert evaluate_expression(
        compile_expression("ZTPRICE(REF(C,1), IF(FINANCE(3)=3 OR FINANCE(3)=4, 0.2, 0.1))", SPEC),
        SPEC,
        FormulaInputs(Security("SZ", "300750"), _bars([10.0, 12.0]), None, None),
    ) == pytest.approx(12.0)

    for invalid_limit in ("ZTPRICE(0, 0.1)", "ZTPRICE(-1, 0.1)", "ZTPRICE(10, -0.1)", "DTPRICE(10, 1)"):
        with pytest.raises(Rejected) as err:
            evaluate_expression(compile_expression(invalid_limit, SPEC), SPEC, FormulaInputs(SEC, None, None, None))
        assert err.value.problem.code == "invalid"

    for removed in (
        "最新价",
        "开盘价",
        "最高价",
        "最低价",
        "昨收价",
        "涨跌幅",
        "成交股数",
        "成交额",
        "竞价成交额",
        "流通股本",
        "总股本",
        "上市自然日数",
        "IOPV",
        "是否场内ETF",
        "DYNAINFO(26)",
        "DYNAINFO(55)",
        "FINANCE(1)",
        "IFNULL(DYNAINFO(7), 0)",
    ):
        with pytest.raises(Rejected) as err:
            compile_expression(removed, SPEC)
        assert err.value.problem.code == "unsupported"
