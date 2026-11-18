"""
汇总需求并复用统一行情只读输入，按配置顺序逐只逐项计算和隔离失败。
"""

from dataclasses import dataclass, replace
from datetime import date, timedelta, timezone
from decimal import Decimal
from math import isfinite
from types import MappingProxyType
from typing import cast

from contracts.common import Clock, RunContext, current_deadline
from contracts.configuration import ConfigurationSnapshot, FactorConfiguration
from contracts.errors import ContractViolation
from contracts.factors import (
    CandidateScreening,
    FactorDefinition,
    FactorInputs,
    FactorRequirement,
    FactorResult,
    FactorUnavailable,
    FactorValue,
    FactorVerdict,
    ScreeningResult,
    SelectionDecision,
    SelectionRun,
)
from contracts.market import (
    DailyBar,
    DailyField,
    HistoryRequest,
    HistoryResult,
    Market,
    OpeningRequest,
    OpeningResult,
    ResultStatus,
    UnifiedMarket,
)
from contracts.pools import BatchStatus, Candidate, CandidateBatch
from factors import configured_plan
from factors.registry import FactorRegistry

_BEIJING = timezone(timedelta(hours=8))


class _InputProblem(ValueError):
    pass


@dataclass(frozen=True)
class _Prepared:
    configuration: FactorConfiguration
    definition: FactorDefinition
    requirement: FactorRequirement
    problem: str = ""


def _requirement(definition: FactorDefinition, configuration: FactorConfiguration) -> _Prepared:
    try:
        result = definition.requirements(MappingProxyType(dict(configuration.parameters)))
        if (
            not isinstance(result, FactorRequirement)
            or type(result.history_count) is not int
            or not 0 <= result.history_count <= 10001
            or type(result.opening) is not bool
            or not isinstance(result.fields, tuple)
            or any(not isinstance(field, DailyField) for field in result.fields)
            or (result.history_count > 0 and not result.fields)
        ):
            raise ValueError
        return _Prepared(configuration, definition, result)
    except Exception:  # noqa: BLE001 — 本地需求回调异常须隔离到该项。
        return _Prepared(configuration, definition, FactorRequirement(0), "因子数据需求声明异常或非法。")


def _history(result: HistoryResult | None, requirement: FactorRequirement, context: RunContext) -> tuple[DailyBar, ...]:
    if not requirement.history_count:
        return ()
    if (
        result is None
        or result.cutoff != context.trading_date - timedelta(days=1)
        or result.calendar.status != ResultStatus.AVAILABLE
    ):
        raise _InputProblem("历史窗口缺失或混入今日数据。")
    expected = result.expected_dates[-requirement.history_count :]
    if (
        len(expected) != requirement.history_count
        or tuple(sorted(set(expected))) != expected
        or any(day > result.cutoff for day in expected)
        or any(
            next((item.is_trading_day for item in result.calendar.days if item.trading_date == day), None) is not True
            for day in expected
        )
    ):
        raise _InputProblem("已确认交易日窗口不足，不用更早成交日凑数。")
    bars = tuple(bar for bar in result.bars if bar.trading_date in expected)
    if tuple(bar.trading_date for bar in bars) != expected:
        raise _InputProblem("历史窗口缺日，不补零或凑数。")
    for bar in bars:
        if bar.security != result.request.security or bar.get(DailyField.TRADING).value is not True:
            raise _InputProblem("历史证券身份不符或窗口含停牌。")
        # 保留旧日线整条非法即不可用的口径；正常缺字段仍只影响需要该字段的因子。
        for item in bar.fields:
            value = item.value
            if value is None:
                continue
            if item.field in (DailyField.TRADING, DailyField.IS_ST):
                if type(value) is not bool:
                    raise _InputProblem("历史交易状态非法。")
            elif (
                not isinstance(value, Decimal)
                or not value.is_finite()
                or (
                    item.field
                    in (DailyField.OPEN, DailyField.HIGH, DailyField.LOW, DailyField.CLOSE, DailyField.PRECLOSE)
                    and value <= 0
                )
                or (item.field in (DailyField.VOLUME, DailyField.AMOUNT) and value < 0)
                or (item.field == DailyField.VOLUME and value != value.to_integral_value())
            ):
                raise _InputProblem("历史价格、有效昨收或数量金额非法。")
        prices = tuple(
            bar.get(field).value for field in (DailyField.OPEN, DailyField.HIGH, DailyField.LOW, DailyField.CLOSE)
        )
        if all(isinstance(value, Decimal) for value in prices):
            opening_price, high, low, close = cast(tuple[Decimal, Decimal, Decimal, Decimal], prices)
            if not low <= min(opening_price, close) <= max(opening_price, close) <= high:
                raise _InputProblem("历史 OHLC 关系非法。")
        for field in requirement.fields:
            if field == DailyField.TRADING:
                continue
            value = bar.get(field).value
            if not isinstance(value, Decimal) or not value.is_finite():
                raise _InputProblem("历史字段缺失、冲突或非有限。")
            if (field != DailyField.CHANGE_PCT and value < 0) or (
                field not in (DailyField.VOLUME, DailyField.AMOUNT, DailyField.CHANGE_PCT) and value == 0
            ):
                raise _InputProblem("历史价格、有效昨收或数量金额非法。")
        published = bar.get(DailyField.CHANGE_PCT).value
        if published is not None:
            close, preclose = bar.get(DailyField.CLOSE).value, bar.get(DailyField.PRECLOSE).value
            if (
                not isinstance(published, Decimal)
                or not published.is_finite()
                or not isinstance(close, Decimal)
                or not close.is_finite()
                or close <= 0
                or not isinstance(preclose, Decimal)
                or not preclose.is_finite()
                or preclose <= 0
                or abs((close / preclose - 1) * 100 - published) > Decimal("0.0001")
            ):
                raise _InputProblem("有效昨收计算的涨幅与日线公布值不一致。")
    return bars


class ScreeningService:
    """
    日历证明下界与总预算由装配显式提供；因子只得到数据，不得到行情客户端。
    """

    def __init__(self, registry: FactorRegistry, clock: Clock, *, calendar_start: date, timeout_seconds: float) -> None:
        if not isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("筛选总预算必须为正秒数。")
        self._registry = registry
        self._clock = clock
        self._calendar_start = calendar_start
        self._timeout_seconds = timeout_seconds

    def screen(
        self, context: RunContext, batch: CandidateBatch, snapshot: ConfigurationSnapshot, market: Market
    ) -> ScreeningResult:
        """
        返回完整批次与全部启用项；淘汰优先于不可计算，无启用项全部通过。
        """
        deadline = current_deadline(self._clock, self._timeout_seconds)
        config = snapshot.configuration
        legacy = snapshot.selection is None
        plan_id = config.selection_plan if config else configured_plan.PLAN_ID
        if batch.status != BatchStatus.VALID:
            reason = batch.reason or "候选批次尚不完整，不能执行方案。"
            return ScreeningResult(
                context,
                tuple(
                    CandidateScreening(stock.security, FactorVerdict.NOT_RUN, (), reason) for stock in batch.candidates
                ),
                (),
                reason,
            )
        self._registry.validate(snapshot.factors)
        if not legacy and self._registry.selection_identity(config) != snapshot.selection:
            raise ContractViolation("接纳时的选股方案版本已不可用。")

        enabled = tuple(item for item in snapshot.factors if item.enabled)
        inputs = cast(UnifiedMarket, market)
        histories: dict[HistoryRequest, HistoryResult | None] = {}
        candidates = tuple(replace(stock, source_opening_change=None) for stock in batch.candidates)
        measurements: dict[Candidate, list[FactorResult]] = {stock: [] for stock in candidates}
        legacy_requirements = (
            tuple(
                _requirement(
                    self._registry.definitions[item.factor_id],
                    replace(item, parameters=tuple(configured_plan.parameters_for_metric(item).items())),
                ).requirement
                for item in enabled
            )
            if legacy
            else ()
        )

        def measure(
            stock: Candidate, step: str, factor_id: str, parameters: tuple[tuple[str, Decimal], ...]
        ) -> FactorResult:
            if stock not in measurements or not step.strip() or any(item.step == step for item in measurements[stock]):
                raise _InputProblem("方案使用了无效证券或重复步骤。")
            history = None
            opening: OpeningResult | None = None
            dates: tuple[date, ...] = ()
            bars: tuple[DailyBar, ...] = ()
            value = None
            basis = ""
            try:
                definition = self._registry.definitions[factor_id]
                if len(dict(parameters)) != len(parameters) or any(
                    not isinstance(number, Decimal) or not number.is_finite() for _, number in parameters
                ):
                    raise _InputProblem("数值因子使用了非法参数。")
                frozen = MappingProxyType(dict(parameters))
                definition.validate_parameters(frozen)
                prepared = _requirement(definition, FactorConfiguration(factor_id, True, parameters))
                requirement = prepared.requirement
                if prepared.problem:
                    raise _InputProblem(prepared.problem)
                if self._clock.now().astimezone(_BEIJING).date() != context.trading_date:
                    raise _InputProblem("筛选已跨日，不能使用旧日期输入。")
                if requirement.history_count:
                    count = max((item.history_count for item in legacy_requirements), default=requirement.history_count)
                    fields = (
                        tuple(dict.fromkeys(field for item in legacy_requirements for field in item.fields))
                        or requirement.fields
                    )
                    request = HistoryRequest(stock.security, context.trading_date, count, self._calendar_start, fields)
                    if request not in histories:
                        try:
                            data = inputs.history(request, deadline)
                            histories[request] = data if data.request == request else None
                        except Exception:  # noqa: BLE001 — 当前输入不可取得，其他步骤仍可继续。
                            histories[request] = None
                    history = histories[request]
                    if history:
                        dates = history.expected_dates[-requirement.history_count :]
                        bars = tuple(bar for bar in history.bars if bar.trading_date in dates)
                    bars = _history(history, requirement, context)
                change = None
                if requirement.opening:
                    dates = (*dates, context.trading_date)
                    request_open = OpeningRequest(stock.security, context.trading_date)
                    opening = inputs.opening(request_open, deadline)
                    if (
                        opening.request != request_open
                        or opening.status != ResultStatus.AVAILABLE
                        or not opening.version
                        or not isinstance(opening.percent, Decimal)
                        or not opening.percent.is_finite()
                        or not opening.opening.usable
                        or not opening.preclose.usable
                        or not opening.evidence
                        or any(item.trading_date != context.trading_date for item in opening.evidence)
                    ):
                        raise _InputProblem("统一行情开盘输入缺失或无效。")
                    change = opening.percent
                outcome = definition.evaluate(
                    FactorInputs(stock.security, context.trading_date, bars, change, opening), frozen
                )
                if (
                    isinstance(outcome, FactorUnavailable)
                    and isinstance(outcome.reason, str)
                    and outcome.reason.strip()
                ):
                    raise _InputProblem(outcome.reason)
                if (
                    not isinstance(outcome, FactorValue)
                    or not isinstance(outcome.value, Decimal)
                    or not outcome.value.is_finite()
                    or not isinstance(outcome.basis, str)
                    or not outcome.basis.strip()
                ):
                    raise _InputProblem("因子返回非法结果或非有限指标。")
                value, basis = outcome.value, outcome.basis
                reason = "指标已计算，由方案决定如何使用。"
            except _InputProblem as exc:
                reason = str(exc)
            except Exception:  # noqa: BLE001 — 本地回调及行情失败不能成为有效指标。
                reason = "因子计算或行情请求异常，本股票该项不可计算。"
            result = FactorResult(
                factor_id,
                FactorVerdict.PASS if value is not None else FactorVerdict.UNCOMPUTABLE,
                value,
                parameters,
                basis or "未取得指标。",
                reason,
                (),
                dates,
                bars,
                opening,
                history.calendar if history else None,
                history.issues if history else (),
                step,
                basis,
            )
            measurements[stock].append(result)
            return result

        run = SelectionRun(candidates, measure)
        try:
            decision = (
                configured_plan.select(run, enabled, config.sort if config else "source", legacy=legacy)
                if plan_id == configured_plan.PLAN_ID
                else self._registry.plans[plan_id].select(run)
            )
            if not isinstance(decision, SelectionDecision):
                raise _InputProblem("选股方案未返回完整决策。")
            for stock, row in zip(candidates, decision.audit, strict=True):
                if stock.security != row.security or any(
                    not any(
                        actual.step == entry.step
                        and actual.factor_id == entry.factor_id
                        and actual.value == entry.value
                        and actual.history == entry.history
                        and actual.opening == entry.opening
                        for entry in row.factors
                    )
                    for actual in measurements[stock]
                ):
                    raise _InputProblem("选股方案审计未覆盖实际输入。")
        except Exception:  # noqa: BLE001 — 可信方案异常及不完整结果不产生买入候选。
            reason = "选股方案执行失败或审计不完整，本轮不交付买入候选。"
            return ScreeningResult(
                context,
                tuple(
                    CandidateScreening(stock.security, FactorVerdict.NOT_RUN, tuple(values), reason)
                    for stock, values in measurements.items()
                ),
                (),
                reason,
            )
        return ScreeningResult(context, decision.audit, None if legacy else decision.ordered, decision.blocked_reason)
