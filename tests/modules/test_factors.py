"""
通过核心入口与隔离 SQLite 验证因子筛选及配置，不依赖真实行情或账户。
"""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from contracts.common import Deadline
from contracts.configuration import FactorConfiguration
from contracts.core import OperationAction, OperationRequest, TaskProgress, TaskStatus
from contracts.errors import ContractViolation
from contracts.factors import FactorVerdict
from contracts.lifecycle import ExecutionMode
from contracts.market import (
    CalendarDay,
    CalendarRequest,
    CalendarResult,
    DailyBar,
    DailyField,
    FieldEvidence,
    FieldValue,
    HistoryRequest,
    HistoryResult,
    MarketIssue,
    OpeningRequest,
    OpeningResult,
    QuoteEvidence,
    QuoteField,
    QuoteValue,
    ResultStatus,
)
from contracts.pools import Candidate
from core.application import Application
from core.workflow import Workflow
from factors.registry import FactorRegistry
from factors.screening import ScreeningService
from pools.service import PoolService
from storage.sqlite.repositories import SQLiteStorage
from tests.fakes.scenario import FixedMarket, Scenario
from tests.modules.test_pools import configuration


class FactorMarket(FixedMarket):
    """
    提供 #42 历史合同的统一行情替身，保留除权及成交额独立算例。
    """

    def __init__(self, scenario: Scenario) -> None:
        super().__init__(scenario.clock)
        self.requests: list[HistoryRequest] = []
        self.opening_valid = True
        self.history_failure = False
        self.history_issues: tuple[MarketIssue, ...] = ()
        self.calendar_unknown = False
        self.rows = []
        for day, close, preclose, volume, amount, high, low in (
            (10, "10", "10", "100", "100000", "10", "10"),
            (11, "12", "10", "200", "200000", "14", "10"),
            (12, "6.6", "6", "300", "300000", "7", "6"),
        ):
            trading_date = date(2026, 11, day)
            evidence = FieldEvidence("offline-history", trading_date, self.clock.now(), 100, "history-1", "fixture-1")
            numbers = (close, high, low, close, preclose, volume, amount)
            fields = tuple(
                FieldValue(field, Decimal(number), (evidence,))
                for field, number in zip(
                    (
                        DailyField.OPEN,
                        DailyField.HIGH,
                        DailyField.LOW,
                        DailyField.CLOSE,
                        DailyField.PRECLOSE,
                        DailyField.VOLUME,
                        DailyField.AMOUNT,
                    ),
                    numbers,
                    strict=True,
                )
            ) + (FieldValue(DailyField.TRADING, True, (evidence,)),)
            self.rows.append(DailyBar(scenario.security, trading_date, fields))

    def is_trading_date(self, trading_date: date) -> bool:
        """
        仅承认本离线算例确认的日期。
        """
        return trading_date == date(2026, 11, 13)

    def history(self, request: HistoryRequest, deadline: Deadline, *, refresh: bool = False) -> HistoryResult:
        """
        返回固定三个已确认交易日；请求必须截至昨日，不用早日补缺。
        """
        self.requests.append(request)
        if self.history_failure:
            raise TimeoutError("离线历史请求超时")
        expected = tuple(date(2026, 11, day) for day in (10, 11, 12))[-request.window :]
        calendar = CalendarResult(
            CalendarRequest(request.security.exchange, request.calendar_start, request.as_of - timedelta(days=1)),
            tuple(
                CalendarDay(day, None if self.calendar_unknown else True, (self.rows[-1].fields[0].evidence[0],))
                for day in expected
            ),
            ResultStatus.UNAVAILABLE if self.calendar_unknown else ResultStatus.AVAILABLE,
        )
        bars = tuple(replace(bar, security=request.security) for bar in self.rows if bar.trading_date in expected)
        return HistoryResult(
            request,
            request.as_of - timedelta(days=1),
            expected,
            bars,
            calendar,
            ResultStatus.AVAILABLE,
            self.history_issues,
        )

    def opening(self, request: OpeningRequest, deadline: Deadline, *, refresh: bool = False) -> OpeningResult:
        """
        返回统一行情固定开盘；获取已超过五秒仍可使用该固定指标。
        """
        evidence = QuoteEvidence(
            "offline-opening",
            request.trading_date,
            None,
            self.clock.now() - timedelta(hours=1),
            self.clock.monotonic() - 3600,
            "opening-shared-1",
            "fixture-1",
            "原生日期",
            "continuous",
            True,
        )
        return OpeningResult(
            request,
            QuoteValue(QuoteField.OPEN, Decimal("9.8"), (evidence,), self.opening_valid),
            QuoteValue(QuoteField.PRECLOSE, Decimal(10), (evidence,), self.opening_valid),
            Decimal(-2) if self.opening_valid else None,
            "opening-shared-1",
            ResultStatus.AVAILABLE if self.opening_valid else ResultStatus.UNAVAILABLE,
        )


def factor(factor_id: str, **parameters: int | str) -> FactorConfiguration:
    """
    样例配置全部使用显式 Decimal 参数。
    """
    return FactorConfiguration(factor_id, True, tuple((key, Decimal(value)) for key, value in parameters.items()))


def setup(
    tmp_path: Path, factors: tuple[FactorConfiguration, ...], registry: FactorRegistry | None = None
) -> tuple[Application, SQLiteStorage, Scenario, FactorMarket]:
    """
    装配真实筛选、股池校验和 SQLite，其余能力留在外部边界替身。
    """
    scenario = Scenario()
    scenario.clock.current = scenario.clock.current.replace(day=13)
    scenario.candidates.batch = replace(scenario.candidates.batch, trading_date=date(2026, 11, 13))
    scenario.candidates.batch = replace(scenario.candidates.batch, source_id="auction_long")
    market = FactorMarket(scenario)
    registry = registry or FactorRegistry()
    screening = ScreeningService(registry, scenario.clock, calendar_start=date(2026, 11, 1), timeout_seconds=10)
    storage = SQLiteStorage.initialize(tmp_path / "data", scenario.snapshot, scenario.storage.get_ledger())
    workflow = Workflow(
        storage,
        scenario.clock,
        scenario.candidates,
        screening,
        market,
        scenario.rules,
        scenario.buying,
        scenario.portfolio,
        scenario.terminal,
        scenario.acceptance,
        rule_inputs=scenario.rule_inputs,
        mode=ExecutionMode.SIMULATION,
        send_gate=scenario.send_gate,
    )
    app = Application(storage, scenario.clock, workflow, pools=PoolService(scenario.candidates, registry))
    app.save_pool("pool-1", replace(configuration(), factors=factors))
    return app, storage, scenario, market


def screen(app: Application, request_id: str = "screen") -> TaskProgress:
    """
    拉取和筛选分开请求；筛选只消费已发布批次，不调用终端。
    """
    app.submit(OperationRequest(f"pull-{request_id}", "pool-1", OperationAction.PULL_CANDIDATES))
    assert app.run_next() is not None
    app.submit(OperationRequest(request_id, "pool-1", OperationAction.SCREEN_CANDIDATES))
    task = app.run_next()
    assert task is not None
    return task


@pytest.mark.parametrize("case", ["opening", "rejected", "empty", "pending", "failed", "conflict"])
def test_pull_and_screen_distinguishes_blocked_and_empty_results(tmp_path: Path, case: str) -> None:
    from contracts.pools import BatchStatus

    app, storage, scenario, market = setup(
        tmp_path,
        (factor("yesterday_change", threshold=0 if case == "rejected" else 10), factor("opening_change", threshold=0)),
    )
    stock = replace(scenario.candidates.batch.candidates[0], source_opening_change=Decimal(-3))
    batch_status = BatchStatus(case) if case in ("pending", "failed", "conflict") else BatchStatus.VALID
    scenario.candidates.batch = replace(
        scenario.candidates.batch, candidates=() if case == "empty" else (stock,), status=batch_status
    )
    market.opening_valid = False
    app.submit(OperationRequest(case, "pool-1", OperationAction.PULL_AND_SCREEN))
    result = app.run_next()
    assert result is not None and result.screening is not None and result.batch is not None
    assert result.screening.ordered == ()
    assert bool(result.screening.blocked_reason) == (case not in ("rejected", "empty"))
    if case == "opening":
        assert result.batch.candidates[0].source_opening_change == Decimal(-3)
        assert result.screening.candidates[0].factors[-1].verdict == FactorVerdict.UNCOMPUTABLE
        assert result.screening.candidates[0].factors[-1].value is None
    elif case == "rejected":
        row = result.screening.candidates[0]
        assert row.verdict == FactorVerdict.REJECT and row.factors[-1].verdict == FactorVerdict.NOT_RUN
    elif case == "empty":
        assert result.status == TaskStatus.COMPLETED and not result.screening.candidates
    else:
        assert result.screening.candidates[0].verdict == FactorVerdict.NOT_RUN
    assert not scenario.terminal.sent
    storage.close()


def test_python_plan_scores_only_survivors_and_does_not_backfill(tmp_path: Path) -> None:
    from contracts.factors import CandidateScreening, SelectionDecision, SelectionPlan, SelectionRun

    def select(run: SelectionRun) -> SelectionDecision:
        first, second, third, fourth = run.candidates
        measurements = {
            stock.security: run.measure(stock, "example", "yesterday_change", ()) for stock in run.candidates
        }
        survivors = tuple(stock for stock in run.candidates if measurements[stock.security].value == 10)
        score = Decimal(len(survivors))
        ranked = sorted(survivors, key=lambda stock: stock.source_order, reverse=True)
        chosen = ranked[:2]
        return SelectionDecision(
            tuple(stock.security for stock in chosen if stock != third),
            tuple(
                CandidateScreening(
                    stock.security,
                    FactorVerdict.PASS if stock in chosen and stock != third else FactorVerdict.REJECT,
                    (measurements[stock.security],),
                    "已入选。" if stock == fourth else "测试方案明确剔除或未入选。",
                    score if stock in ranked else None,
                    ranked.index(stock) + 1 if stock in ranked else None,
                )
                for stock in (first, second, third, fourth)
            ),
        )

    registry = FactorRegistry(
        plans=(SelectionPlan("test-selection", "2", "测试方案", ("等分评分，同分逆序，截取后二次剔除",), select),)
    )
    app, storage, scenario, market = setup(tmp_path, (), registry)
    app.save_pool("pool-1", replace(configuration(), selection_plan="test-selection"))
    template = scenario.candidates.batch.candidates[0]
    candidates = tuple(
        replace(template, security=replace(template.security, code=f"60000{index}"), source_order=index)
        for index in range(1, 5)
    )
    scenario.candidates.batch = replace(scenario.candidates.batch, candidates=candidates)
    original = market.history

    class PerStockMarket(FactorMarket):
        def history(self, request: HistoryRequest, deadline: Deadline, *, refresh: bool = False) -> HistoryResult:
            result = original(request, deadline, refresh=refresh)
            if request.security == candidates[0].security:
                bar = result.bars[-1]
                return replace(
                    result,
                    bars=(
                        replace(
                            bar,
                            fields=tuple(
                                replace(item, value=Decimal(6)) if item.field == DailyField.CLOSE else item
                                for item in bar.fields
                            ),
                        ),
                    ),
                )
            return result

    market.__class__ = PerStockMarket
    app.submit(OperationRequest("python-plan", "pool-1", OperationAction.PULL_AND_SCREEN))
    task = app.run_next()
    assert task is not None and task.status == TaskStatus.COMPLETED and task.screening is not None
    assert task.snapshot.selection is not None and task.snapshot.selection.version == "2"
    assert task.screening.ordered == (candidates[3].security,)
    assert [(row.rank, row.score) for row in task.screening.candidates] == [
        (None, None),
        (3, Decimal(3)),
        (2, Decimal(3)),
        (1, Decimal(3)),
    ]
    assert not scenario.terminal.sent
    storage.close()
    reopened = SQLiteStorage.open(tmp_path / "data")
    assert reopened.get_task("python-plan") == task
    reopened.close()


def test_scheduled_plans_share_raw_batch_only_within_same_pool_and_strategy(tmp_path: Path) -> None:
    from contextlib import closing

    from contracts.configuration import CombinationConfiguration, ConfigurationSnapshot
    from contracts.factors import CandidateScreening, SelectionDecision, SelectionPlan, SelectionRun
    from contracts.management import AutomationSettings
    from contracts.pools import CandidateBatch
    from scheduler.service import SchedulerService

    def reverse_order(run: SelectionRun) -> SelectionDecision:
        ranked = tuple(reversed(run.candidates))
        return SelectionDecision(
            tuple(item.security for item in ranked),
            tuple(
                CandidateScreening(item.security, FactorVerdict.PASS, (), "入选。", rank=ranked.index(item) + 1)
                for item in run.candidates
            ),
        )

    registry = FactorRegistry(plans=(SelectionPlan("reverse", "2", "逆序方案", ("以来源逆序入选",), reverse_order),))
    _, database, scenario, _ = setup(tmp_path, (), registry)
    with closing(database) as storage:
        first = scenario.candidates.batch.candidates[0]
        second = replace(first, security=replace(first.security, code="600001"), source_order=1)
        batch = replace(scenario.candidates.batch, candidates=(replace(first, source_order=0), second))
        reads = 0

        class NewBatchSource:
            def acquire(self, snapshot: ConfigurationSnapshot, trading_date: date) -> CandidateBatch:
                nonlocal reads
                reads += 1
                return replace(
                    batch,
                    batch_id=f"batch-{reads}",
                    pool_id=snapshot.pool_id,
                    source_id=snapshot.source_id,
                    trading_date=trading_date,
                    fetched_at=scenario.clock.now(),
                )

        source = NewBatchSource()
        screening = ScreeningService(registry, scenario.clock, calendar_start=date(2026, 11, 1), timeout_seconds=10)
        workflow = Workflow(
            storage,
            scenario.clock,
            source,
            screening,
            FactorMarket(scenario),
            scenario.rules,
            scenario.buying,
            scenario.portfolio,
            scenario.terminal,
            scenario.acceptance,
            rule_inputs=scenario.rule_inputs,
            mode=ExecutionMode.SIMULATION,
            send_gate=scenario.send_gate,
        )
        app = Application(storage, scenario.clock, workflow, pools=PoolService(source, registry))
        forward = CombinationConfiguration("forward", "auction_long", True, "10:00", "10:01", 30)
        reverse = replace(forward, combination_id="reverse", selection_plan="reverse")
        app.save_pool("pool-1", replace(configuration(), combinations=(forward, reverse)))
        app.save_pool("pool-2", replace(configuration(), combinations=(reverse,)))
        app.save_automation_settings(AutomationSettings(5, False))
        scheduler = SchedulerService(app, scenario.clock)
        scheduler.rebuild()
        assert app.run_next() is None
        scenario.clock.current += timedelta(seconds=30)
        scenario.clock.seconds += 30
        scheduler.dispatch()
        regular, reversed_order, another_pool = app.run_next(), app.run_next(), app.run_next()
        assert regular is not None and reversed_order is not None and another_pool is not None
        assert (
            regular.screening is not None
            and reversed_order.screening is not None
            and another_pool.screening is not None
        )
        assert regular.context.batch_id == reversed_order.context.batch_id == "batch-1"
        assert another_pool.context.batch_id == "batch-3"
        assert regular.screening.ordered == (first.security, second.security)
        assert reversed_order.screening.ordered == another_pool.screening.ordered == (second.security, first.security)
        assert len({item.context.operation_id for item in (regular, reversed_order, another_pool)}) == 3
        assert not scenario.terminal.sent


def test_volume_ratio_preserves_window_boundary_and_persistent_explanations(tmp_path: Path) -> None:
    app, storage, scenario, market = setup(tmp_path, (factor("volume_ratio", period=2, threshold=2),))
    task = screen(app)
    assert task.status == TaskStatus.COMPLETED and task.screening is not None
    assert task.batch is not None
    assert task.screening.context == task.context and task.context.batch_id == task.batch.batch_id
    candidate = task.screening.candidates[0]
    assert candidate.verdict == FactorVerdict.PASS
    result = candidate.factors[0]
    assert result.value == Decimal(2)
    assert result.input_dates == (date(2026, 11, 10), date(2026, 11, 11), date(2026, 11, 12))
    assert result.history_evidence and result.history_evidence[0].source_time is None
    assert (
        result.comparison
        and result.reason
        and result.parameters == factor("volume_ratio", period=2, threshold=2).parameters
    )
    assert len(market.requests) == 1 and market.requests[0].window == 3
    assert scenario.terminal.sent == []
    storage.close()
    reopened = SQLiteStorage.open(tmp_path / "data")
    assert reopened.get_task("screen") == task
    reopened.close()


def test_seven_factors_preserve_adjusted_prices_units_and_common_opening_version(tmp_path: Path) -> None:
    configured = (
        factor("volume_ratio", period=2, threshold=2),
        factor("cumulative_change", period=2, threshold=32),
        factor("yesterday_change", threshold=10),
        factor("opening_change", threshold=-2),
        factor("ma_deviation", period=2, lower=4, upper=5),
        factor("average_amount", period=2, lower=25, upper=25),
        factor("range_amplitude", period=2, lower=40, upper=40),
    )
    app, storage, scenario, market = setup(tmp_path, configured)
    task = screen(app)
    assert task.screening is not None
    result = task.screening.candidates[0]
    assert result.verdict == FactorVerdict.PASS
    assert tuple(item.factor_id for item in result.factors) == tuple(item.factor_id for item in configured)
    for item, expected in zip(result.factors, ("2", "32", "10", "-2", None, "250000", "40"), strict=True):
        if expected is not None:
            assert item.value == Decimal(expected)
    assert result.factors[4].value is not None
    assert float(result.factors[4].value) == pytest.approx(4.7619047619)
    assert result.factors[3].opening_version == "opening-shared-1"
    assert result.factors[3].opening is not None and result.factors[3].opening.evidence
    assert "万元" in result.factors[5].comparison
    assert len(market.requests) == 1 and market.requests[0].window == 3
    assert scenario.terminal.sent == []
    storage.close()
    reopened = SQLiteStorage.open(tmp_path / "data")
    assert reopened.get_task("screen") == task
    reopened.close()


@pytest.mark.parametrize(
    "problem", ["missing", "suspended", "zero_volume", "reference", "nonfinite", "price", "opening", "history"]
)
def test_failures_stay_local_and_rejection_precedes_uncomputable(tmp_path: Path, problem: str) -> None:
    configured = (
        factor("volume_ratio", period=2, threshold=2),
        factor("opening_change", threshold=-3),
        factor("yesterday_change", threshold=-1),
    )
    app, storage, scenario, market = setup(tmp_path, configured)
    if problem == "missing":
        market.rows.pop(0)
    elif problem == "suspended":
        market.rows[0] = replace_field(market.rows[0], DailyField.TRADING, False)
    elif problem == "zero_volume":
        for index in (0, 1):
            market.rows[index] = replace_field(market.rows[index], DailyField.VOLUME, Decimal(0))
    elif problem in ("reference", "nonfinite"):
        market.rows[-1] = replace_field(
            market.rows[-1], DailyField.PRECLOSE, Decimal(0) if problem == "reference" else Decimal("NaN")
        )
    elif problem == "price":
        market.rows[-1] = replace_field(market.rows[-1], DailyField.LOW, Decimal(0))
    elif problem == "opening":
        market.opening_valid = False
    else:
        market.history_failure = True
    task = screen(app)
    assert task.status == TaskStatus.COMPLETED and task.screening is not None
    result = task.screening.candidates[0]
    assert len(result.factors) == 3 and result.verdict == FactorVerdict.REJECT
    expected = {
        "missing": ("uncomputable", "reject", "reject"),
        "suspended": ("uncomputable", "reject", "reject"),
        "zero_volume": ("uncomputable", "reject", "reject"),
        "reference": ("uncomputable", "reject", "uncomputable"),
        "nonfinite": ("uncomputable", "reject", "uncomputable"),
        "price": ("uncomputable", "reject", "uncomputable"),
        "opening": ("pass", "uncomputable", "reject"),
        "history": ("uncomputable", "reject", "uncomputable"),
    }
    assert tuple(item.verdict.value for item in result.factors) == expected[problem]
    assert all(item.reason and item.comparison for item in result.factors)
    assert scenario.terminal.sent == []
    storage.close()


def replace_field(bar: DailyBar, field: DailyField, value: Decimal | bool | None) -> DailyBar:
    """
    修改离线边界响应；原只读输入对象仍保持不变。
    """
    original = bar.get(field)
    return replace(
        bar, fields=tuple(item for item in bar.fields if item.field != field) + (replace(original, value=value),)
    )


@pytest.mark.parametrize(
    "configured",
    [
        (factor("yesterday_change"),),
        (FactorConfiguration("missing", False, ()),),
        (factor("volume_ratio", period=0, threshold=1),),
        (factor("volume_ratio", period="1.5", threshold=1),),
        (factor("volume_ratio", period=10001, threshold=1),),
        (factor("volume_ratio", period=1, threshold=-1),),
        (factor("ma_deviation", period=2, lower=2, upper=1),),
        (factor("average_amount", period=1, lower=-1, upper=1),),
        (factor("range_amplitude", period=1, lower=-1, upper=1),),
        (factor("opening_change", threshold="NaN"),),
        (factor("yesterday_change", threshold="Infinity"),),
        (factor("yesterday_change", threshold=1, extra=1),),
        (FactorConfiguration("yesterday_change", False, ()),) * 2,
        (FactorConfiguration("yesterday_change", True, (("threshold", Decimal(1)), ("threshold", Decimal(2)))),),
    ],
)
def test_invalid_configuration_never_activates_version(
    tmp_path: Path, configured: tuple[FactorConfiguration, ...]
) -> None:
    app, storage, _, _ = setup(tmp_path, ())
    previous = app.get_pool("pool-1").configuration
    with pytest.raises(ContractViolation):
        app.save_pool("pool-1", replace(configuration(), factors=configured))
    assert app.get_pool("pool-1").configuration == previous
    storage.close()


@pytest.mark.parametrize("disabled", [False, True])
def test_no_enabled_factors_adds_no_filter_and_does_not_query_market(tmp_path: Path, disabled: bool) -> None:
    configured = (FactorConfiguration("volume_ratio", False, ()),) if disabled else ()
    app, storage, scenario, market = setup(tmp_path, configured)
    task = screen(app)
    assert task.screening is not None and task.screening.candidates[0].verdict == FactorVerdict.PASS
    assert task.screening.candidates[0].factors == () and market.requests == []
    assert scenario.terminal.sent == []
    storage.close()


def test_signed_change_and_published_reference_validation(tmp_path: Path) -> None:
    app, storage, _, market = setup(
        tmp_path,
        (
            factor("yesterday_change", threshold=-5),
            factor("cumulative_change", period=1, threshold=-11),
        ),
    )
    for field in (DailyField.OPEN, DailyField.HIGH, DailyField.LOW, DailyField.CLOSE):
        market.rows[-1] = replace_field(market.rows[-1], field, Decimal("5.4"))
    first = screen(app)
    assert first.screening is not None
    assert [item.value for item in first.screening.candidates[0].factors] == [Decimal(-10), Decimal(-10)]
    assert first.screening.candidates[0].verdict == FactorVerdict.PASS
    market.rows[-1] = replace_field(market.rows[-1], DailyField.CHANGE_PCT, Decimal(10))
    second = screen(app, "changed")
    assert second.screening is not None and second.screening.candidates[0].verdict == FactorVerdict.UNCOMPUTABLE
    storage.close()


def local_file(directory: Path, key: str, evaluate: str, requirement: str = "FactorRequirement(0)") -> Path:
    """
    写入测试用户信任的本地定义，使用与内置相同的公共合同。
    """
    directory.mkdir(exist_ok=True)
    path = directory / f"{key}.py"
    path.write_text(
        "from decimal import Decimal\n"
        "from contracts.factors import FactorDefinition, FactorRequirement, FactorValue\n"
        f"def evaluate(inputs, parameters):\n{evaluate}\n"
        f"FACTOR = FactorDefinition('{key}', '可信本地样例', lambda p: None, lambda p: {requirement}, evaluate)\n",
        encoding="utf-8",
    )
    return path


@pytest.mark.parametrize(
    "callback",
    [
        "    return {'passed': True}",
        "    return FactorValue(Decimal('NaN'), '指标')",
        "    return FactorValue(Decimal('Infinity'), '指标')",
        "    return FactorValue(Decimal(1), 1)",
        "    raise RuntimeError('内部秘密不可回显')",
        "    parameters['threshold'] = Decimal(99)\n    return FactorValue(Decimal(1), '指标')",
        "    inputs.trading_date = None\n    return FactorValue(Decimal(1), '指标')",
    ],
)
def test_local_invalid_results_and_input_mutation_are_isolated(tmp_path: Path, callback: str) -> None:
    directory = tmp_path / "factors"
    local_file(directory, "local", callback)
    app, storage, scenario, _ = setup(
        tmp_path, (factor("local", threshold=1), factor("yesterday_change", threshold=-1)), FactorRegistry(directory)
    )
    scenario.candidates.batch = replace(
        scenario.candidates.batch,
        candidates=(*scenario.candidates.batch.candidates, Candidate(replace(scenario.security, code="000002"), 2)),
    )
    task = screen(app)
    assert task.screening is not None and len(task.screening.candidates) == 2
    for item in task.screening.candidates:
        assert item.verdict == FactorVerdict.REJECT
        assert [result.verdict for result in item.factors] == [FactorVerdict.UNCOMPUTABLE, FactorVerdict.REJECT]
        assert "内部秘密" not in item.factors[0].reason
        assert item.factors[0].parameters == factor("local", threshold=1).parameters
    storage.close()


@pytest.mark.parametrize("requirement", ["1 / 0", "-1", "'2'", "FactorRequirement(-1)", "FactorRequirement(10002)"])
def test_invalid_local_requirement_is_local(tmp_path: Path, requirement: str) -> None:
    directory = tmp_path / "factors"
    local_file(directory, "local", "    return None", requirement)
    app, storage, _, _ = setup(
        tmp_path, (factor("local"), factor("yesterday_change", threshold=-1)), FactorRegistry(directory)
    )
    task = screen(app)
    assert task.screening is not None and task.status == TaskStatus.COMPLETED
    assert [item.verdict for item in task.screening.candidates[0].factors] == [
        FactorVerdict.UNCOMPUTABLE,
        FactorVerdict.REJECT,
    ]
    storage.close()


def test_local_load_once_failure_and_duplicate_only_block_related_configuration(tmp_path: Path) -> None:
    directory = tmp_path / "factors"
    path = local_file(
        directory,
        "local",
        "    if inputs.security.code == '000001':\n        raise RuntimeError('内部错误')\n"
        "    return FactorValue(Decimal(3), '可信本地算例。')",
    )
    registry = FactorRegistry(directory)
    path.write_text("raise RuntimeError('启动加载失败')", encoding="utf-8")
    app, storage, scenario, _ = setup(tmp_path, (factor("local", threshold=5),), registry)
    scenario.candidates.batch = replace(
        scenario.candidates.batch,
        candidates=(*scenario.candidates.batch.candidates, Candidate(replace(scenario.security, code="000002"), 2)),
    )
    task = screen(app)
    assert task.screening is not None
    assert [item.verdict for item in task.screening.candidates] == [FactorVerdict.UNCOMPUTABLE, FactorVerdict.PASS]
    restarted = FactorRegistry(directory)
    assert restarted.failures
    restarted.validate(())
    with pytest.raises(ContractViolation):
        restarted.validate((factor("local", threshold=5),))
    path = local_file(directory, "local", "    return None")
    (directory / "duplicate.py").write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    duplicated = FactorRegistry(directory)
    with pytest.raises(ContractViolation):
        duplicated.validate((factor("local", threshold=5),))
    duplicated.validate((factor("yesterday_change", threshold=10),))
    storage.close()


def test_screening_retains_accepted_configuration_after_new_version_and_restart(tmp_path: Path) -> None:
    app, storage, _, _ = setup(tmp_path, (factor("yesterday_change", threshold=10),))
    screen(app)
    accepted = app.submit(OperationRequest("old-version", "pool-1", OperationAction.SCREEN_CANDIDATES))
    updated = app.save_pool("pool-1", replace(configuration(), factors=(factor("yesterday_change", threshold=0),)))
    original = app.run_next()
    assert original is not None and original.screening is not None
    assert original.snapshot == accepted.snapshot and original.snapshot.version + 1 == updated.version
    assert original.screening.context.snapshot_id == accepted.snapshot.snapshot_id
    assert original.screening.candidates[0].verdict == FactorVerdict.PASS
    app.submit(OperationRequest("new-version", "pool-1", OperationAction.SCREEN_CANDIDATES))
    latest = app.run_next()
    assert latest is not None and latest.screening is not None
    assert latest.screening.candidates[0].verdict == FactorVerdict.REJECT
    assert latest.batch == original.batch
    storage.close()
    reopened = SQLiteStorage.open(tmp_path / "data")
    assert reopened.get_task("old-version") == original and reopened.get_task("new-version") == latest
    reopened.close()


def test_screening_requires_published_batch_and_blocks_stale_date(tmp_path: Path) -> None:
    app, storage, scenario, market = setup(tmp_path, (factor("yesterday_change", threshold=10),))
    app.submit(OperationRequest("no-batch", "pool-1", OperationAction.SCREEN_CANDIDATES))
    blocked = app.run_next()
    assert blocked is not None and blocked.status == TaskStatus.BLOCKED and blocked.screening is None
    assert market.requests == []
    screen(app)
    app.submit(OperationRequest("old-day", "pool-1", OperationAction.SCREEN_CANDIDATES))
    scenario.clock.current += timedelta(days=1)
    blocked = app.run_next()
    assert blocked is not None and blocked.status == TaskStatus.BLOCKED and blocked.screening is None
    assert scenario.terminal.sent == []
    storage.close()


@pytest.mark.parametrize(
    "factor_id,parameters,expected",
    [
        ("volume_ratio", {"period": 2, "threshold": "2.01"}, "reject"),
        ("cumulative_change", {"period": 2, "threshold": "32.01"}, "reject"),
        ("yesterday_change", {"threshold": "9.99"}, "reject"),
        ("opening_change", {"threshold": "-2.01"}, "reject"),
        ("average_amount", {"period": 2, "lower": 26, "upper": 27}, "reject"),
        ("range_amplitude", {"period": 2, "lower": 41, "upper": 42}, "reject"),
        ("ma_deviation", {"period": 2, "lower": 5, "upper": 6}, "reject"),
        ("ma_deviation", {"period": 1, "lower": 0, "upper": 0}, "pass"),
    ],
)
def test_formula_thresholds_and_closed_intervals(
    tmp_path: Path, factor_id: str, parameters: dict[str, int | str], expected: str
) -> None:
    app, storage, _, _ = setup(tmp_path, (factor(factor_id, **parameters),))
    task = screen(app)
    assert task.screening is not None and task.screening.candidates[0].verdict.value == expected
    storage.close()


def test_history_input_is_frozen_and_failed_local_factor_keeps_following_factor(tmp_path: Path) -> None:
    directory = tmp_path / "factors"
    path = local_file(
        directory,
        "local",
        "    inputs.history[0].fields[0].value = Decimal(99)\n    return FactorValue(Decimal(1), '输入写入样例')",
        "FactorRequirement(1, (DailyField.CLOSE, DailyField.TRADING))",
    )
    path.write_text("from contracts.market import DailyField\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    app, storage, _, market = setup(
        tmp_path, (factor("local"), factor("yesterday_change", threshold=10)), FactorRegistry(directory)
    )
    original = tuple(market.rows)
    task = screen(app)
    assert task.screening is not None
    result = task.screening.candidates[0]
    assert result.verdict == FactorVerdict.UNCOMPUTABLE
    assert [item.verdict for item in result.factors] == [FactorVerdict.UNCOMPUTABLE, FactorVerdict.PASS]
    assert tuple(market.rows) == original and result.factors[1].value == Decimal(10)
    storage.close()


def test_history_gaps_keep_original_calendar_and_source_failure_evidence_after_restart(tmp_path: Path) -> None:
    app, storage, _, market = setup(tmp_path, (factor("volume_ratio", period=2, threshold=2),))
    market.rows.pop(0)
    market.history_issues = (MarketIssue("missing_day", "offline-history", "缺少窗口记录", date(2026, 11, 10)),)
    task = screen(app)
    assert task.screening is not None
    result = task.screening.candidates[0].factors[0]
    assert result.verdict == FactorVerdict.UNCOMPUTABLE
    assert result.history_issues == market.history_issues
    assert result.calendar is not None and result.calendar.days[0].evidence
    storage.close()
    reopened = SQLiteStorage.open(tmp_path / "data")
    assert reopened.get_task("screen") == task
    reopened.close()
