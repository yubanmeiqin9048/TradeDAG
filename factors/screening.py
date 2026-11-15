"""
汇总需求并复用统一行情只读输入，按配置顺序逐只逐项计算和隔离失败。
"""

from dataclasses import dataclass
from datetime import date, timedelta, timezone
from decimal import Decimal
from math import isfinite
from types import MappingProxyType
from typing import cast

from contracts.common import Clock, RunContext, current_deadline
from contracts.configuration import ConfigurationSnapshot, FactorConfiguration
from contracts.factors import (
    CandidateScreening,
    FactorDefinition,
    FactorInputs,
    FactorRequirement,
    FactorResult,
    FactorValue,
    FactorVerdict,
    ScreeningResult,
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
from contracts.pools import CandidateBatch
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
        self._registry.validate(snapshot.factors)
        prepared = tuple(
            _requirement(self._registry.definitions[item.factor_id], item) for item in snapshot.factors if item.enabled
        )
        count = max((item.requirement.history_count for item in prepared), default=0)
        fields = tuple(dict.fromkeys(field for item in prepared for field in item.requirement.fields))
        deadline = current_deadline(self._clock, self._timeout_seconds)
        candidates = []
        for candidate in batch.candidates:
            history = None
            if count:
                try:
                    request = HistoryRequest(
                        candidate.security, context.trading_date, count, self._calendar_start, fields
                    )
                    history = cast(UnifiedMarket, market).history(request, deadline)
                    if history.request != request:
                        history = None
                except Exception:  # noqa: BLE001 — 行情失败不影响开盘项及其他证券。
                    history = None
            opening: OpeningResult | None = None
            if any(item.requirement.opening for item in prepared):
                try:
                    opening = cast(UnifiedMarket, market).opening(
                        OpeningRequest(candidate.security, context.trading_date), deadline
                    )
                except Exception:  # noqa: BLE001 — 开盘失败不影响历史项及其他证券。
                    opening = None
            factors = []
            for item in prepared:
                requirement = item.requirement
                dates = (
                    history.expected_dates[-requirement.history_count :]
                    if history and requirement.history_count
                    else ()
                )
                bars = (
                    tuple(bar for bar in history.bars if bar.trading_date in dates)
                    if history and requirement.history_count
                    else ()
                )
                factor_opening = opening if requirement.opening else None
                if requirement.opening:
                    dates = (*dates, context.trading_date)
                value = None
                verdict = FactorVerdict.UNCOMPUTABLE
                comparison = (
                    "; ".join(f"{key}={number}" for key, number in item.configuration.parameters) or "无参数条件。"
                )
                reason = "输入不足。"
                try:
                    if item.problem:
                        raise _InputProblem(item.problem)
                    if self._clock.now().astimezone(_BEIJING).date() != context.trading_date:
                        raise _InputProblem("筛选已跨日，不能使用旧日期输入。")
                    bars = _history(history, requirement, context)
                    change = None
                    if requirement.opening:
                        if (
                            opening is None
                            or opening.request != OpeningRequest(candidate.security, context.trading_date)
                            or opening.status != ResultStatus.AVAILABLE
                            or not opening.version
                            or not isinstance(opening.percent, Decimal)
                            or not opening.percent.is_finite()
                            or not opening.opening.usable
                            or not opening.preclose.usable
                            or not opening.evidence
                            or any(evidence.trading_date != context.trading_date for evidence in opening.evidence)
                        ):
                            raise _InputProblem("统一行情开盘输入缺失或无效。")
                        change = opening.percent
                    outcome = item.definition.evaluate(
                        FactorInputs(candidate.security, context.trading_date, bars, change, factor_opening),
                        MappingProxyType(dict(item.configuration.parameters)),
                    )
                    if (
                        not isinstance(outcome, FactorValue)
                        or not isinstance(outcome.value, Decimal)
                        or not outcome.value.is_finite()
                        or type(outcome.passed) is not bool
                        or not isinstance(outcome.condition, str)
                        or not outcome.condition.strip()
                        or not isinstance(outcome.reason, str)
                        or not outcome.reason.strip()
                    ):
                        raise _InputProblem("因子返回非法结果或非有限指标。")
                    value, comparison, reason = outcome.value, outcome.condition, outcome.reason
                    verdict = FactorVerdict.PASS if outcome.passed else FactorVerdict.REJECT
                except _InputProblem as exc:
                    reason = str(exc)
                except Exception:  # noqa: BLE001 — 本地算法失败、参数写入或非法算术只影响本股票该项。
                    reason = "因子计算异常，本股票该项不可计算。"
                factors.append(
                    FactorResult(
                        item.configuration.factor_id,
                        verdict,
                        value,
                        item.configuration.parameters,
                        comparison,
                        reason,
                        (),
                        dates,
                        bars,
                        factor_opening,
                        history.calendar if history and requirement.history_count else None,
                        history.issues if history and requirement.history_count else (),
                    )
                )
            verdict = (
                FactorVerdict.REJECT
                if any(item.verdict == FactorVerdict.REJECT for item in factors)
                else FactorVerdict.UNCOMPUTABLE
                if any(item.verdict == FactorVerdict.UNCOMPUTABLE for item in factors)
                else FactorVerdict.PASS
            )
            candidates.append(CandidateScreening(candidate.security, verdict, tuple(factors)))
        return ScreeningResult(context, tuple(candidates))
