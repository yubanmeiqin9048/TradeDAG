"""
验证并发工作流的请求合并、独立期限与跨轮纯历史公式复用。
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Event
from unittest.mock import Mock, patch

import pytest

from contracts.common import Problem, Rejected
from contracts.data import InputSpec
from contracts.formulas import Definition, Output, Parameter
from factors import service as formulas
from factors.service import FormulaService
from market.service import MarketService
from tests.test_formula_engine import fixture
from tests.test_market_service import FakeReader, _quote
from tests.test_strategy_catalog import END, STOCK, Clock


@pytest.mark.parametrize("method", ["history", "quote_many", "facts_many"])
def test_same_read_waits_with_independent_deadline_and_reuses_success(method):
    clock = Clock()
    reader = FakeReader(clock)
    market = MarketService(clock, reader)
    entered, release = Event(), Event()
    original = getattr(reader, method)

    def blocked(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return original(*args, **kwargs)

    def request(deadline):
        if method == "history":
            return market.history(STOCK, InputSpec("day", "none", False, 3), clock.now(), deadline)
        if method == "quote_many":
            quote = market.quote_many((STOCK,), deadline, fields=("last",))[STOCK]
            assert not isinstance(quote, Problem)
            return quote.stamp
        facts = market.facts_many((STOCK,), deadline, fields=("total_shares",))[STOCK]
        assert not isinstance(facts, Problem) and facts.finance_stamp is not None
        return facts.finance_stamp

    with patch.object(reader, method, side_effect=blocked) as reads, ThreadPoolExecutor(2) as pool:
        first = pool.submit(request, END)
        try:
            assert entered.wait(5)
            with pytest.raises(Rejected) as failure:
                request(clock.now() + timedelta(milliseconds=10))
            assert failure.value.problem.code == "timeout"
            assert reads.call_count == 1
            second = pool.submit(request, END)
        finally:
            release.set()
        assert first.result() == second.result()
        assert reads.call_count == 1


def test_history_refresh_and_failures_do_not_poison_following_reads():
    clock = Clock()
    reader = FakeReader(clock)
    market = MarketService(clock, reader)
    spec = InputSpec("day", "none", False, 5)
    with (
        patch.object(reader, "history", side_effect=Rejected(Problem("read_failed", "离线失败"))),
        pytest.raises(Rejected),
    ):
        market.history(STOCK, spec, clock.now(), END)
    full = market.history(STOCK, spec, clock.now(), END)
    short = market.history(STOCK, replace(spec, window=2), clock.now(), END)
    assert short.stamp == full.stamp and short.bars == full.bars[-2:]
    refreshed = market.history(STOCK, spec, clock.now(), END, refresh=True)
    assert refreshed.stamp != full.stamp
    assert market.history(STOCK, spec, clock.now(), END) == refreshed
    assert len(reader.calls) == 2


def test_history_factor_reuse_requires_same_definition_parameters_and_evidence():
    service = FormulaService(Mock(), Mock())
    definition = Definition("price", "价格", "X:C+N;", (Parameter("N", "integer", 1, 1, 5),), (Output("X", "number"),))
    snapshot, inputs = fixture(definition, "X", 3)
    next_run = replace(snapshot, run_id="next", snapshot_id="second")
    assert inputs.history is not None
    history = inputs.history
    with patch.object(formulas, "evaluate", wraps=formulas.evaluate) as compute:
        service.evaluate(snapshot, inputs)["X"] = 0
        assert service.evaluate(next_run, inputs) == {"X": 13}
        assert compute.call_count == 1
        changed = replace(snapshot, use=replace(snapshot.use, parameters={"N": 2}))
        assert service.evaluate(changed, inputs) == {"X": 14}
        edited = replace(snapshot, definition=replace(definition, text="X:C-N;"))
        assert service.evaluate(edited, inputs) == {"X": 11}
        refreshed = replace(history, stamp=replace(history.stamp, input_id="refresh"))
        service.evaluate(snapshot, replace(inputs, history=refreshed))
        assert compute.call_count == 4
        live = replace(inputs, current=_quote(Clock()))
        service.evaluate(snapshot, live)
        service.evaluate(snapshot, live)
        assert compute.call_count == 6


def test_history_filter_caches_false_but_not_in_progress_or_failed_inputs():
    service = FormulaService(Mock(), Mock())
    snapshot, inputs = fixture(Definition("signal", "判断", "C<1;", (), ()), None, 3)
    assert inputs.history is not None
    live_spec = replace(snapshot.use.inputs, include_in_progress=True)
    live = replace(snapshot, use=replace(snapshot.use, inputs=live_spec))
    with patch.object(formulas, "matches", wraps=formulas.matches) as compute:
        for _ in range(2):
            assert not service.matches(snapshot, inputs)
            assert not service.matches(live, replace(inputs, history=replace(inputs.history, spec=live_spec)))
            with pytest.raises(Rejected):
                service.matches(snapshot, replace(inputs, history=replace(inputs.history, bars=())))
        assert compute.call_count == 5
