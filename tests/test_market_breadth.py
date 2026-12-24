from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from app.plugin_api import MarketBreadth, MarketBreadthHistory, check_plugin
from app.plugin_api.market import (
    MARKET_API_VERSION,
    MARKET_CAPABILITY_ID,
    MarketCapability,
    StopSignal,
)
from app.plugin_api.market import (
    MarketBreadth as MarketCapBreadth,
)
from app.plugin_api.market import (
    MarketBreadthHistory as MarketCapBreadthHistory,
)
from app.plugins import ManagedMarketReader
from contracts.common import BEIJING, Problem, Rejected, Security
from contracts.data import History, InputSpec, Quote, SecurityFacts, Stamp


class _Clock:
    def __init__(self, now: datetime) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return self._now.timestamp()


class _MinimalMarket(MarketCapability):
    def quote(self, security: Security, deadline: datetime, *, stop: StopSignal | None = None) -> Quote:
        raise Rejected(Problem("unsupported", "unused"))

    def quote_many(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, Quote | Problem]:
        raise Rejected(Problem("unsupported", "unused"))

    def facts(
        self,
        security: Security,
        deadline: datetime,
        *,
        financial: bool = False,
        stop: StopSignal | None = None,
    ) -> SecurityFacts:
        raise Rejected(Problem("unsupported", "unused"))

    def facts_many(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, SecurityFacts | Problem]:
        raise Rejected(Problem("unsupported", "unused"))

    def history(
        self,
        security: Security,
        spec: InputSpec,
        as_of: datetime,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> History:
        raise Rejected(Problem("unsupported", "unused"))


def _stamp(now: datetime, *, source: str = "raw") -> Stamp:
    return Stamp(uuid4().hex, now, None, now.astimezone(BEIJING).date(), source)


def _breadth(
    day: date,
    now: datetime,
    *,
    up_count: int | None = 3000,
    down_count: int | None = 1500,
    flat_count: int | None = 200,
    up_ratio: Decimal | None = Decimal("0.6383"),
    limit_up_count: int | None = 80,
    limit_down_count: int | None = 5,
    broken_limit_count: int | None = 20,
    seal_rate: Decimal | None = Decimal("0.8"),
    highest_board: int | None = 6,
    total_amount: Decimal | None = Decimal(1200000000000),
    problems: tuple[Problem, ...] = (),
    source: str = "raw",
) -> MarketBreadth:
    return MarketBreadth(
        trading_date=day,
        stamp=_stamp(now, source=source),
        up_count=up_count,
        down_count=down_count,
        flat_count=flat_count,
        up_ratio=up_ratio,
        limit_up_count=limit_up_count,
        limit_down_count=limit_down_count,
        broken_limit_count=broken_limit_count,
        seal_rate=seal_rate,
        highest_board=highest_board,
        total_amount=total_amount,
        problems=problems,
    )


def test_market_v4_contract_exports_and_default_unsupported(tmp_path: Path) -> None:
    assert MARKET_CAPABILITY_ID == "market"
    assert MARKET_API_VERSION == 4
    assert MarketBreadth is MarketCapBreadth
    assert MarketBreadthHistory is MarketCapBreadthHistory

    now = datetime(2026, 4, 15, 10, 30, tzinfo=BEIJING)
    deadline = now + timedelta(seconds=10)
    cap = _MinimalMarket()
    with pytest.raises(Rejected) as live_err:
        cap.market_breadth(deadline)
    assert live_err.value.problem.code == "unsupported"

    with pytest.raises(Rejected) as hist_err:
        cap.market_breadth_history((date(2026, 4, 14),), now, deadline)
    assert hist_err.value.problem.code == "unsupported"

    sample = _breadth(date(2026, 4, 15), now)
    hist = MarketBreadthHistory(stamp=_stamp(now), records=(sample,))

    class _BreadthCap(_MinimalMarket):
        def market_breadth(self, deadline: datetime, *, stop: StopSignal | None = None) -> MarketBreadth:
            assert stop is not None
            return sample

        def market_breadth_history(
            self,
            days: tuple[date, ...],
            as_of: datetime,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> MarketBreadthHistory:
            assert stop is not None
            return hist

    wrapped = ManagedMarketReader("demo", _BreadthCap())
    assert wrapped.market_breadth(deadline) == sample
    assert wrapped.market_breadth_history((date(2026, 4, 14),), now, deadline) == hist

    demo_dir = Path(__file__).resolve().parents[1] / "examples" / "market_plugins" / "demo"
    ok, msg = check_plugin(demo_dir)
    assert ok, msg
    assert "market:v4" in msg

    v3_dir = tmp_path / "v3_plugin"
    pkg = v3_dir / "v3_pkg"
    pkg.mkdir(parents=True)
    (v3_dir / "pyproject.toml").write_text(
        """[project]
name = "tradedag-v3-demo"
version = "1.0.0"
requires-python = ">=3.14"

[project.entry-points."tradedag.plugins"]
v3demo = "v3_pkg:Plugin"

[tool.tradedag]
plugin_id = "v3demo"
name = "旧版行情"
framework_version = 2

[tool.tradedag.capabilities]
market = 3
""",
        encoding="utf-8",
    )
    (pkg / "__init__.py").write_text(
        """from app.plugin_api import ConfigField, ConfigValue, Plugin

class Plugin(Plugin):
    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        return ()

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        return dict(config)

    def start(self) -> None:
        return None

    def capability(self, capability_id: str) -> object | None:
        return None

    def close(self) -> None:
        return None
""",
        encoding="utf-8",
    )
    ok_v3, msg_v3 = check_plugin(v3_dir)
    assert not ok_v3
    assert "不兼容" in msg_v3


def test_market_service_live_breadth_cache_freshness_and_errors() -> None:
    from market.service import MarketRouter, MarketService

    now = datetime(2026, 4, 15, 10, 30, tzinfo=BEIJING)
    clock = _Clock(now)
    calls: list[str] = []
    live_error: Rejected | None = None
    live_value: MarketBreadth | None = None

    class _Cap(_MinimalMarket):
        def market_breadth(self, deadline: datetime, *, stop: StopSignal | None = None) -> MarketBreadth:
            calls.append("live")
            if live_error is not None:
                raise live_error
            assert live_value is not None
            return live_value

    service = MarketService(clock, _Cap(), source="demo_src")
    router = MarketRouter(service)
    deadline = now + timedelta(seconds=10)

    live_value = _breadth(
        date(2026, 4, 15),
        now,
        seal_rate=None,
        problems=(Problem("missing_input", "封板率缺失", field="seal_rate"),),
        source="raw",
    )
    first = router.market_breadth(deadline)
    assert first.stamp.source == "demo_src"
    assert first.up_count == 3000
    assert first.seal_rate is None
    assert first.problems[0].field == "seal_rate"
    assert len(calls) == 1

    clock._now = now + timedelta(seconds=5)
    assert router.market_breadth(clock.now() + timedelta(seconds=10)) == first
    assert len(calls) == 1

    clock._now = now + timedelta(seconds=6)
    live_value = _breadth(date(2026, 4, 15), clock.now(), up_count=3200, source="raw")
    second = router.market_breadth(clock.now() + timedelta(seconds=10))
    assert second.up_count == 3200
    assert len(calls) == 2

    clock._now = now + timedelta(seconds=12)
    live_value = _breadth(date(2026, 4, 14), clock.now(), source="raw")
    with pytest.raises(Rejected) as wrong_day:
        router.market_breadth(clock.now() + timedelta(seconds=10))
    assert wrong_day.value.problem.code == "invalid"

    live_error = Rejected(Problem("read_failed", "上游断开"))
    with pytest.raises(Rejected) as failed:
        router.market_breadth(clock.now() + timedelta(seconds=10))
    assert failed.value.problem.code == "read_failed"


def test_market_service_breadth_history_calendar_cache_and_errors() -> None:
    from collections.abc import Callable

    from market.service import MarketRouter, MarketService

    now = datetime(2026, 4, 15, 10, 30, tzinfo=BEIJING)
    clock = _Clock(now)
    requested: list[tuple[date, ...]] = []
    hist_error: Rejected | None = None
    hist_builder: Callable[[tuple[date, ...]], MarketBreadthHistory] | None = None

    class _Cap(_MinimalMarket):
        def market_breadth_history(
            self,
            days: tuple[date, ...],
            as_of: datetime,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> MarketBreadthHistory:
            requested.append(days)
            if hist_error is not None:
                raise hist_error
            assert hist_builder is not None
            return hist_builder(days)

    service = MarketService(clock, _Cap(), source="demo_src")
    router = MarketRouter(service)
    d1, d2, d3 = date(2026, 4, 13), date(2026, 4, 14), date(2026, 4, 15)
    deadline = now + timedelta(seconds=10)

    def build_initial(days: tuple[date, ...]) -> MarketBreadthHistory:
        assert d3 not in days
        records = tuple(
            _breadth(day, now, up_count=2000 + idx * 100, source="raw")
            for idx, day in enumerate(reversed(days))
            if day != d2
        )
        return MarketBreadthHistory(stamp=_stamp(now, source="raw"), records=records)

    hist_builder = build_initial
    hist = router.market_breadth_history((d3, d2, d1), now, deadline)
    assert requested == [(d1, d2)]
    assert hist.stamp.source == "demo_src"
    assert [r.trading_date for r in hist.records] == [d1]
    assert hist.records[0].stamp.source == "demo_src"

    def build_second(days: tuple[date, ...]) -> MarketBreadthHistory:
        assert days == (d2,)
        return MarketBreadthHistory(
            stamp=_stamp(now, source="raw"),
            records=(_breadth(d2, now, up_count=2500, source="raw"),),
        )

    hist_builder = build_second
    hist2 = router.market_breadth_history((d1, d2, d3), now, deadline)
    assert requested == [(d1, d2), (d2,)]
    assert [r.trading_date for r in hist2.records] == [d1, d2]
    assert [r.up_count for r in hist2.records] == [2100, 2500]

    d0 = date(2026, 4, 10)

    def build_transient(days: tuple[date, ...]) -> MarketBreadthHistory:
        del days
        return MarketBreadthHistory(
            stamp=_stamp(now, source="raw"),
            records=(
                _breadth(d0, now, up_count=None, problems=(Problem("read_failed", "临时故障", field="up_count"),)),
            ),
        )

    hist_builder = build_transient
    hist_transient = router.market_breadth_history((d0,), now, deadline)
    assert len(hist_transient.records) == 1
    assert hist_transient.records[0].problems[0].code == "read_failed"

    def build_recovered(days: tuple[date, ...]) -> MarketBreadthHistory:
        del days
        return MarketBreadthHistory(
            stamp=_stamp(now, source="raw"),
            records=(_breadth(d0, now, up_count=1800),),
        )

    hist_builder = build_recovered
    hist_recovered = router.market_breadth_history((d0,), now, deadline)
    assert hist_recovered.records[0].up_count == 1800

    d_dup = date(2026, 4, 9)

    def build_dup(days: tuple[date, ...]) -> MarketBreadthHistory:
        del days
        return MarketBreadthHistory(
            stamp=_stamp(now, source="raw"),
            records=(_breadth(d_dup, now), _breadth(d_dup, now)),
        )

    hist_builder = build_dup
    with pytest.raises(Rejected) as dup_err:
        router.market_breadth_history((d_dup,), now, deadline)
    assert dup_err.value.problem.code == "read_failed"

    hist_error = Rejected(Problem("read_failed", "历史接口失败"))
    with pytest.raises(Rejected) as pub_err:
        router.market_breadth_history((date(2026, 4, 8),), now, deadline)
    assert pub_err.value.problem.code == "read_failed"


def test_formula_engine_breadth_scalar_and_window_ops() -> None:
    from contracts.formulas import Definition, FormulaInputs, FormulaSnapshot, FormulaUse
    from factors.engine import evaluate, matches
    from factors.language import BREADTH_FIELDS, language_catalog
    from factors.validation import dependencies, select, validate_definition

    expected_tokens = {
        "全市场上涨家数": "up_count",
        "全市场下跌家数": "down_count",
        "全市场平盘家数": "flat_count",
        "全市场上涨占比": "up_ratio",
        "全市场涨停家数": "limit_up_count",
        "全市场跌停家数": "limit_down_count",
        "全市场炸板家数": "broken_limit_count",
        "全市场封板率": "seal_rate",
        "全市场最高连板数": "highest_board",
        "全市场成交额": "total_amount",
    }
    assert expected_tokens == BREADTH_FIELDS
    cat = language_catalog()
    assert set(cat["breadth_fields"]) == set(expected_tokens)
    breadth_meta = [f for f in cat["fields"] if f["group"] == "market_breadth"]
    assert {f["name"] for f in breadth_meta} == set(expected_tokens)

    sec = Security("SH", "000001")
    now = datetime(2026, 4, 15, 10, 30, tzinfo=BEIJING)
    d1, d2, d3, d4 = date(2026, 4, 10), date(2026, 4, 13), date(2026, 4, 14), date(2026, 4, 15)

    scalar_def = Definition("b_scalar", "广度标量", "全市场上涨占比 > 0.6 AND 全市场涨停家数 >= 50", (), ())
    req = validate_definition(scalar_def)
    assert req.mode == "none"
    assert req.uses_history is False
    assert req.minimum_bars == 0
    scalar_use = FormulaUse("b_scalar", (), {}, InputSpec("5m", "none", True, 1))
    scalar_deps = dependencies(select(scalar_def, scalar_use))
    assert scalar_deps.breadth_fields == ("limit_up_count", "up_ratio")
    assert scalar_deps.breadth_days == 0
    assert scalar_deps.breadth_live is True
    assert scalar_deps.minimum_bars == 0
    assert scalar_deps.constant_only is False

    live = _breadth(d4, now, up_ratio=Decimal("0.65"), limit_up_count=60)
    snap = FormulaSnapshot("s1", "r1", scalar_def, scalar_use)
    assert matches(snap, FormulaInputs(sec, None, None, None, market_breadth=live)) is True

    missing_live = _breadth(d4, now, up_ratio=None, limit_up_count=60)
    with pytest.raises(Rejected) as missing_err:
        matches(snap, FormulaInputs(sec, None, None, None, market_breadth=missing_live))
    assert missing_err.value.problem.code == "missing_input"
    assert missing_err.value.problem.field == "up_ratio"

    unrelated_err_live = _breadth(
        d4,
        now,
        up_ratio=Decimal("0.65"),
        limit_up_count=60,
        seal_rate=None,
        problems=(Problem("read_failed", "封板率故障", field="seal_rate"),),
    )
    assert matches(snap, FormulaInputs(sec, None, None, None, market_breadth=unrelated_err_live)) is True

    from contracts.formulas import Output

    coalesce_def = Definition(
        "b_coalesce",
        "广度回退",
        "VAL:COALESCE(全市场封板率, 全市场上涨占比);",
        (),
        (Output("VAL", "number"),),
    )
    coalesce_use = FormulaUse("b_coalesce", ("VAL",), {}, InputSpec("day", "none", True, 1))
    coalesce_snap = FormulaSnapshot("s2", "r1", coalesce_def, coalesce_use)
    missing_seal = _breadth(
        d4,
        now,
        up_ratio=Decimal("0.55"),
        seal_rate=None,
        problems=(Problem("missing_input", "封板率缺失", field="seal_rate"),),
    )
    assert evaluate(coalesce_snap, FormulaInputs(sec, None, None, None, market_breadth=missing_seal)) == {
        "VAL": pytest.approx(0.55)
    }

    failed_seal = _breadth(
        d4,
        now,
        up_ratio=Decimal("0.55"),
        seal_rate=None,
        problems=(Problem("read_failed", "封板率公共读取失败", field="seal_rate"),),
    )
    with pytest.raises(Rejected) as rf_err:
        evaluate(coalesce_snap, FormulaInputs(sec, None, None, None, market_breadth=failed_seal))
    assert rf_err.value.problem.code == "read_failed"

    ma_def = Definition(
        "b_ma",
        "广度均线与连板",
        "AVG3:MA(全市场成交额, 3); PREV1:REF(全市场涨停家数, 1); SUM3:SUM(全市场上涨家数, 3); HI3:HHV(全市场最高连板数, 3); LO3:LLV(全市场跌停家数, 3); CNT3:COUNT(全市场封板率 >= 0.7, 3); STREAK:BARSLASTCOUNT(全市场涨停家数 >= 50);",
        (),
        (
            Output("AVG3", "number"),
            Output("PREV1", "number"),
            Output("SUM3", "number"),
            Output("HI3", "number"),
            Output("LO3", "number"),
            Output("CNT3", "number"),
            Output("STREAK", "number"),
        ),
    )
    ma_req = validate_definition(ma_def)
    assert ma_req.minimum_bars == 3
    assert ma_req.uses_history is False

    bad_period_use = FormulaUse("b_ma", ("AVG3",), {}, InputSpec("5m", "none", False, 4))
    with pytest.raises(Rejected) as bad_period:
        select(ma_def, bad_period_use)
    assert bad_period.value.problem.code == "invalid"

    short_window_use = FormulaUse("b_ma", ("AVG3",), {}, InputSpec("day", "none", False, 2))
    with pytest.raises(Rejected) as short_win:
        select(ma_def, short_window_use)
    assert short_win.value.problem.code == "invalid"

    closed_use = FormulaUse(
        "b_ma",
        ("AVG3", "PREV1", "SUM3", "HI3", "LO3", "CNT3", "STREAK"),
        {},
        InputSpec("day", "none", False, 4),
    )
    closed_deps = dependencies(select(ma_def, closed_use))
    assert closed_deps.breadth_days == 4
    assert closed_deps.breadth_live is False
    assert closed_deps.minimum_bars == 0

    records = (
        _breadth(
            d1,
            now,
            up_count=1000,
            limit_up_count=30,
            limit_down_count=10,
            seal_rate=Decimal("0.6"),
            highest_board=4,
            total_amount=Decimal(100),
        ),
        _breadth(
            d2,
            now,
            up_count=2000,
            limit_up_count=40,
            limit_down_count=8,
            seal_rate=Decimal("0.7"),
            highest_board=5,
            total_amount=Decimal(200),
        ),
        _breadth(
            d3,
            now,
            up_count=3000,
            limit_up_count=60,
            limit_down_count=3,
            seal_rate=Decimal("0.8"),
            highest_board=7,
            total_amount=Decimal(300),
        ),
        _breadth(
            d4,
            now,
            up_count=4000,
            limit_up_count=70,
            limit_down_count=2,
            seal_rate=Decimal("0.9"),
            highest_board=6,
            total_amount=Decimal(400),
        ),
    )
    hist = MarketBreadthHistory(stamp=_stamp(now), records=records)
    ma_snap = FormulaSnapshot("s3", "r1", ma_def, closed_use)
    vals = evaluate(
        ma_snap,
        FormulaInputs(sec, None, None, None, market_breadth_history=hist, market_breadth_days=(d1, d2, d3, d4)),
    )
    assert vals == {
        "AVG3": pytest.approx(300.0),
        "PREV1": pytest.approx(60.0),
        "SUM3": pytest.approx(9000.0),
        "HI3": pytest.approx(7.0),
        "LO3": pytest.approx(2.0),
        "CNT3": pytest.approx(3.0),
        "STREAK": pytest.approx(2.0),
    }

    gap_hist = MarketBreadthHistory(stamp=_stamp(now), records=(records[0], records[1], records[3]))
    with pytest.raises(Rejected) as gap_err:
        evaluate(
            ma_snap,
            FormulaInputs(sec, None, None, None, market_breadth_history=gap_hist, market_breadth_days=(d1, d2, d3, d4)),
        )
    assert gap_err.value.problem.code == "missing_input"

    live_mix_use = FormulaUse("b_ma", ("AVG3",), {}, InputSpec("day", "none", True, 3))
    live_mix_deps = dependencies(select(ma_def, live_mix_use))
    assert live_mix_deps.breadth_days == 3
    assert live_mix_deps.breadth_live is True
    live_mix_snap = FormulaSnapshot("s4", "r1", ma_def, live_mix_use)
    live_d4 = _breadth(d4, now, total_amount=Decimal(700))
    live_mix_vals = evaluate(
        live_mix_snap,
        FormulaInputs(
            sec,
            None,
            None,
            None,
            market_breadth=live_d4,
            market_breadth_history=MarketBreadthHistory(stamp=_stamp(now), records=(records[1], records[2])),
            market_breadth_days=(d2, d3, d4),
        ),
    )
    assert live_mix_vals == {"AVG3": pytest.approx(400.0)}


def test_formula_engine_mixed_stock_history_and_breadth() -> None:
    from contracts.data import Bar, History
    from contracts.formulas import Definition, FormulaInputs, FormulaSnapshot, FormulaUse, Output
    from factors.engine import evaluate
    from factors.validation import dependencies, select

    sec = Security("SH", "600000")
    now = datetime(2026, 4, 15, 10, 30, tzinfo=BEIJING)
    d1, d2, d3 = date(2026, 4, 13), date(2026, 4, 14), date(2026, 4, 15)

    def _bar(day: date, close: Decimal) -> Bar:
        return Bar(
            datetime(day.year, day.month, day.day, 9, 30, tzinfo=BEIJING),
            datetime(day.year, day.month, day.day, 15, 0, tzinfo=BEIJING),
            True,
            close,
            close,
            close,
            close,
            Decimal(1000),
            Decimal(10000),
        )

    spec = InputSpec("day", "none", False, 3)
    stock_hist = History(sec, spec, _stamp(now), (_bar(d1, Decimal(10)), _bar(d2, Decimal(11)), _bar(d3, Decimal(12))))

    mixed_scalar_def = Definition(
        "m1",
        "股广混算标量",
        "OK:C > MA(C, 2) AND 全市场上涨占比 > 0.6;",
        (),
        (Output("OK", "signal"),),
    )
    m1_use = FormulaUse("m1", ("OK",), {}, spec)
    m1_deps = dependencies(select(mixed_scalar_def, m1_use))
    assert m1_deps.history_fields == ("close",)
    assert m1_deps.minimum_bars == 2
    assert m1_deps.breadth_days == 0
    assert m1_deps.breadth_live is True
    assert evaluate(
        FormulaSnapshot("ms1", "r1", mixed_scalar_def, m1_use),
        FormulaInputs(sec, stock_hist, None, None, market_breadth=_breadth(d3, now, up_ratio=Decimal("0.7"))),
    ) == {"OK": 1.0}

    mixed_series_def = Definition(
        "m2",
        "股广混算序列",
        "OK:C > MA(C, 3) AND 全市场成交额 > MA(全市场成交额, 2);",
        (),
        (Output("OK", "signal"),),
    )
    m2_use = FormulaUse("m2", ("OK",), {}, spec)
    m2_deps = dependencies(select(mixed_series_def, m2_use))
    assert m2_deps.minimum_bars == 3
    assert m2_deps.breadth_days == 2
    assert m2_deps.breadth_live is False
    bh = MarketBreadthHistory(
        stamp=_stamp(now),
        records=(
            _breadth(d2, now, total_amount=Decimal(100)),
            _breadth(d3, now, total_amount=Decimal(200)),
        ),
    )
    assert evaluate(
        FormulaSnapshot("ms2", "r1", mixed_series_def, m2_use),
        FormulaInputs(sec, stock_hist, None, None, market_breadth_history=bh, market_breadth_days=(d2, d3)),
    ) == {"OK": 1.0}


def test_fields_catalog_and_graph_validation_for_market_breadth() -> None:
    from contracts.formulas import CompareCondition, Comparison, ConditionGroup, ConstantValue, FieldRefValue
    from contracts.workflows import Graph, Node, RouteNode, RouteRule, SecuritiesNode
    from factors.language import BREADTH_FIELDS
    from scheduler.fields import MARKET_BREADTH_FIELD_SPECS, collect_available_fields, static_field_catalog
    from scheduler.graph import inspect_graph

    assert len(MARKET_BREADTH_FIELD_SPECS) == 10
    assert {s.expression_token for s in MARKET_BREADTH_FIELD_SPECS} == set(BREADTH_FIELDS)
    assert {s.field for s in MARKET_BREADTH_FIELD_SPECS} == set(BREADTH_FIELDS.values())
    assert len(static_field_catalog()["market_breadth"]) == 10

    sec = Security("SH", "600000")
    graph = Graph(
        nodes=(
            Node("s", 0, 0, True, SecuritiesNode("securities", (sec,)), name="股票"),
            Node(
                "r",
                160,
                0,
                True,
                RouteNode(
                    "route",
                    (
                        RouteRule(
                            "rule-1",
                            "涨停多",
                            ConditionGroup(
                                "all",
                                (
                                    CompareCondition(
                                        FieldRefValue("market_breadth", "limit_up_count"),
                                        Comparison("ge", ConstantValue(50)),
                                    ),
                                ),
                            ),
                        ),
                    ),
                ),
                name="广度分流",
            ),
        ),
        edges=(),
    )
    available = collect_available_fields(graph, "r", query="广度")
    assert len(available) == 10
    assert {f.namespace for f in available} == {"market_breadth"}

    from contracts.workflows import Edge

    wired = Graph(
        nodes=graph.nodes,
        edges=(Edge("e1", "s", "out", "r", "in", "data"),),
    )
    _, issues = inspect_graph(wired)
    assert issues == ()

    bad_sec_graph = Graph(
        nodes=(
            graph.nodes[0],
            Node(
                "r",
                160,
                0,
                True,
                RouteNode(
                    "route",
                    (
                        RouteRule(
                            "rule-1",
                            "涨停多",
                            ConditionGroup(
                                "all",
                                (
                                    CompareCondition(
                                        FieldRefValue("market_breadth", "limit_up_count", security=sec),
                                        Comparison("ge", ConstantValue(50)),
                                    ),
                                ),
                            ),
                        ),
                    ),
                ),
                name="坏参考证券",
            ),
        ),
        edges=wired.edges,
    )
    _, sec_issues = inspect_graph(bad_sec_graph)
    assert any(p.code == "invalid" and p.field == "security" for p in sec_issues)

    bad_field_graph = Graph(
        nodes=(
            graph.nodes[0],
            Node(
                "r",
                160,
                0,
                True,
                RouteNode(
                    "route",
                    (
                        RouteRule(
                            "rule-1",
                            "未知",
                            ConditionGroup(
                                "all",
                                (
                                    CompareCondition(
                                        FieldRefValue("market_breadth", "not_a_field"),
                                        Comparison("ge", ConstantValue(1)),
                                    ),
                                ),
                            ),
                        ),
                    ),
                ),
                name="坏字段",
            ),
        ),
        edges=wired.edges,
    )
    _, field_issues = inspect_graph(bad_field_graph)
    assert any(p.code == "invalid" and p.field == "field" for p in field_issues)


def test_http_api_breadth_catalog_validate_and_trial_e2e(tmp_path: Path) -> None:
    from tests.test_trading_journeys import Scene

    scene = Scene(tmp_path)
    with scene.open() as s:
        cat = s.call("GET", "field-catalog")
        assert len(cat["fields"]["market_breadth"]) == 10
        assert len(cat["language"]["breadth_fields"]) == 10
        assert len([f for f in cat["language"]["fields"] if f["group"] == "market_breadth"]) == 10

        val_res = s.call(
            "POST",
            "formulas/validate",
            {
                "formula_id": "breadth_chk",
                "name": "广度校验",
                "text": "AVG3:MA(全市场成交额, 3);",
                "parameters": [],
                "outputs": [{"name": "AVG3", "kind": "number"}],
            },
        )
        assert val_res["valid"] is True
        assert val_res["input_requirement"]["minimum_bars"] == 3

        market_cap = s.market_capability
        market_cap.calls.clear()
        today = s.clock.now().astimezone(BEIJING).date()
        prev_days = s.http.app.state.market.previous_trading_days(today - timedelta(days=1), 3)
        live_record = _breadth(
            today,
            s.clock.now(),
            up_ratio=Decimal("0.68"),
            limit_up_count=75,
            seal_rate=None,
            total_amount=Decimal(1000),
            problems=(Problem("missing_input", "封板率暂无", field="seal_rate"),),
        )
        hist_records = tuple(
            _breadth(day, s.clock.now(), total_amount=Decimal(str((idx + 1) * 100)), limit_up_count=40 + idx * 10)
            for idx, day in enumerate(prev_days)
        )
        market_cap.breadth_live = live_record
        market_cap.breadth_history = hist_records

        scalar_trial = s.call(
            "POST",
            "formulas/trial-batch",
            {
                "mode": "security",
                "security": {"market": "SH", "code": "000001"},
                "definition": {
                    "formula_id": "b_live",
                    "name": "实时广度",
                    "text": "全市场上涨占比 > 0.6",
                    "parameters": [],
                    "outputs": [],
                },
                "use": {
                    "formula_id": "b_live",
                    "outputs": [],
                    "parameters": {},
                    "inputs": {"period": "day", "adjustment": "none", "include_in_progress": True, "window": 1},
                },
            },
        )
        assert scalar_trial["items"][0]["status"] == "matched"
        assert scalar_trial["items"][0]["inputs"]["全市场上涨占比"] == pytest.approx(0.68)
        assert any(name == "market_breadth" for name, _ in market_cap.calls)
        assert not any(name == "market_breadth_history" for name, _ in market_cap.calls)

        missing_trial = s.call(
            "POST",
            "formulas/trial-batch",
            {
                "mode": "security",
                "security": {"market": "SH", "code": "000001"},
                "expression": {"kind": "expression", "text": "全市场封板率"},
            },
        )
        assert missing_trial["items"][0]["status"] == "not_computable"
        assert missing_trial["items"][0]["problem"]["code"] == "missing_input"

        field_ref_trial = s.call(
            "POST",
            "formulas/trial-batch",
            {
                "mode": "security",
                "security": {"market": "SH", "code": "000001"},
                "value_spec": {"kind": "field", "namespace": "market_breadth", "field": "limit_up_count"},
            },
        )
        assert field_ref_trial["items"][0]["status"] == "ok"
        assert field_ref_trial["items"][0]["outputs"]["limit_up_count"] == pytest.approx(75.0)

        market_cap.calls.clear()
        closed_trial = s.call(
            "POST",
            "formulas/trial-batch",
            {
                "mode": "security",
                "security": {"market": "SH", "code": "000001"},
                "definition": {
                    "formula_id": "b_hist",
                    "name": "历史广度均额",
                    "text": "AVG3:MA(全市场成交额, 3); STREAK:BARSLASTCOUNT(全市场涨停家数 >= 50);",
                    "parameters": [],
                    "outputs": [{"name": "AVG3", "kind": "number"}, {"name": "STREAK", "kind": "number"}],
                },
                "use": {
                    "formula_id": "b_hist",
                    "outputs": ["AVG3", "STREAK"],
                    "parameters": {},
                    "inputs": {"period": "day", "adjustment": "none", "include_in_progress": False, "window": 3},
                },
            },
        )
        assert closed_trial["items"][0]["status"] == "ok"
        assert closed_trial["items"][0]["outputs"]["AVG3"] == pytest.approx(200.0)
        assert closed_trial["items"][0]["outputs"]["STREAK"] == pytest.approx(2.0)
        assert any(name == "market_breadth_history" for name, _ in market_cap.calls)
        assert not any(name == "market_breadth" for name, _ in market_cap.calls)

        s.clock.at = s.clock.at + timedelta(seconds=10)
        market_cap.breadth_live = _breadth(
            today,
            s.clock.now(),
            up_ratio=Decimal("0.68"),
            limit_up_count=75,
            seal_rate=None,
            total_amount=Decimal(1000),
            problems=(Problem("missing_input", "封板率暂无", field="seal_rate"),),
        )
        market_cap.calls.clear()
        live_mix_trial = s.call(
            "POST",
            "formulas/trial-batch",
            {
                "mode": "security",
                "security": {"market": "SH", "code": "000001"},
                "definition": {
                    "formula_id": "b_mix",
                    "name": "盘中含当日广度",
                    "text": "AVG3:MA(全市场成交额, 3);",
                    "parameters": [],
                    "outputs": [{"name": "AVG3", "kind": "number"}],
                },
                "use": {
                    "formula_id": "b_mix",
                    "outputs": ["AVG3"],
                    "parameters": {},
                    "inputs": {"period": "day", "adjustment": "none", "include_in_progress": True, "window": 3},
                },
            },
        )
        assert live_mix_trial["items"][0]["status"] == "ok"
        assert live_mix_trial["items"][0]["outputs"]["AVG3"] == pytest.approx(500.0)
        assert not any(name == "market_breadth_history" for name, _ in market_cap.calls)
        assert any(name == "market_breadth" for name, _ in market_cap.calls)

        s.clock.at = s.clock.at + timedelta(seconds=10)
        market_cap.breadth_error = Rejected(Problem("read_failed", "广度接口断开"))
        resp = s.http.post(
            "formulas/trial-batch",
            json={
                "mode": "security",
                "security": {"market": "SH", "code": "000001"},
                "expression": {"kind": "expression", "text": "全市场上涨占比"},
            },
        )
        assert resp.status_code >= 400
        assert resp.json()["code"] == "read_failed"


def test_multi_output_breadth_history_and_live_use_per_output_breadth_days() -> None:
    from contracts.formulas import Definition, FormulaInputs, FormulaSnapshot, FormulaUse, Output
    from factors.engine import evaluate

    now = datetime(2026, 4, 15, 10, 30, tzinfo=BEIJING)
    d1, d2, d3, d4 = date(2026, 4, 10), date(2026, 4, 13), date(2026, 4, 14), date(2026, 4, 15)
    history = MarketBreadthHistory(
        stamp=_stamp(now),
        records=(
            _breadth(d1, now, up_count=1000, total_amount=Decimal(100)),
            _breadth(d2, now, up_count=1500, total_amount=Decimal(200)),
            _breadth(d3, now, up_count=2000, total_amount=Decimal(300)),
        ),
    )
    live = _breadth(d4, now, up_count=3456, total_amount=Decimal(900))
    definition = Definition(
        formula_id="mix_live_hist",
        name="广度混算",
        text="AVG3:MA(全市场成交额, 3); UP:全市场上涨家数;",
        parameters=(),
        outputs=(Output("AVG3", "number"), Output("UP", "number")),
    )
    use = FormulaUse(
        formula_id="mix_live_hist",
        outputs=("AVG3", "UP"),
        parameters={},
        inputs=InputSpec("day", "none", include_in_progress=False, window=3),
    )
    snap = FormulaSnapshot("s1", "r1", definition, use)
    inputs = FormulaInputs(
        subject=Security("SH", "000001"),
        history=None,
        current=None,
        position=None,
        market_breadth=live,
        market_breadth_history=history,
        market_breadth_days=(d1, d2, d3),
    )
    result = evaluate(snap, inputs)
    assert result["AVG3"] == pytest.approx(200.0)
    assert result["UP"] == pytest.approx(3456.0)
