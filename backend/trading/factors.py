import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from functools import partial
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from pydantic_core import InitErrorDetails

from trading.market_data import (
    CalendarService,
    DailyBar,
    HistoryResult,
    HistoryService,
    SourceError,
)

FactorStatus = Literal["passed", "rejected", "uncomputable"]


class FactorConfiguration(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    factor_id: str = Field(min_length=1)
    enabled: bool
    parameters: dict[str, Any]


class ThresholdParameters(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    threshold: float


class PeriodThresholdParameters(ThresholdParameters):
    period: int = Field(ge=1, le=10000)


class RatioParameters(PeriodThresholdParameters):
    threshold: float = Field(ge=0)


class RangeParameters(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    period: int = Field(ge=1, le=10000)
    lower: float
    upper: float

    @model_validator(mode="after")
    def ordered_range(self) -> "RangeParameters":
        if self.lower > self.upper:
            raise ValueError("区间下限不能大于上限。")
        return self


class NonnegativeRangeParameters(RangeParameters):
    lower: float = Field(ge=0)
    upper: float = Field(ge=0)


@dataclass(frozen=True)
class FactorInputs:
    stock_code: str
    trading_date: date
    history: tuple[DailyBar, ...]
    opening_change: Decimal | None = None


@dataclass(frozen=True)
class FactorValue:
    value: Decimal
    condition: str
    passed: bool
    reason: str


@dataclass(frozen=True)
class FactorDefinition:
    factor_id: str
    name: str
    parameters: type[BaseModel]
    required_history: Callable[[Mapping[str, Any]], int]
    evaluate: Callable[[FactorInputs, Mapping[str, Any]], FactorValue]
    needs_opening: bool = False


def builtin_value(
    factor_id: str, inputs: FactorInputs, parameters: Mapping[str, Any]
) -> FactorValue:
    bars = inputs.history
    if factor_id == "volume_ratio":
        mean = sum(bar.volume for bar in bars[:-1]) / Decimal(parameters["period"])
        if mean == 0:
            raise ValueError("前 N 日均量为零，量比不可计算。")
        value = bars[-1].volume / mean
    elif factor_id == "cumulative_change":
        multiple = Decimal(1)
        for bar in bars:
            multiple *= bar.close / bar.preclose
        value = (multiple - 1) * 100
    elif factor_id == "yesterday_change":
        value = (bars[-1].close / bars[-1].preclose - 1) * 100
    elif factor_id == "opening_change":
        if inputs.opening_change is None:
            raise ValueError("开盘涨幅缺失或语义未验收。")
        value = inputs.opening_change
    elif factor_id == "average_amount":
        value = sum(bar.amount for bar in bars) / Decimal(len(bars))
    else:
        adjusted = []
        coefficient = Decimal(1)
        for index in range(len(bars) - 1, -1, -1):
            bar = bars[index]
            adjusted.append(
                (bar.close * coefficient, bar.high * coefficient, bar.low * coefficient)
            )
            if index:
                coefficient *= bar.preclose / bars[index - 1].close
        if factor_id == "ma_deviation":
            value = (
                adjusted[0][0]
                / (sum((item[0] for item in adjusted), Decimal(0)) / len(adjusted))
                - 1
            ) * 100
        else:
            low = min(item[2] for item in adjusted)
            if low <= 0:
                raise ValueError("调整后最低价非正，区间振幅不可计算。")
            value = (max(item[1] for item in adjusted) - low) / low * 100
    if "threshold" in parameters:
        threshold = Decimal(str(parameters["threshold"]))
        minimum = factor_id in {"volume_ratio", "cumulative_change"}
        passed = value >= threshold if minimum else value <= threshold
        unit = " 倍" if factor_id == "volume_ratio" else "%"
        condition = f"指标 {'≥' if minimum else '≤'} {threshold}{unit}"
    else:
        lower, upper = (Decimal(str(parameters[key])) for key in ("lower", "upper"))
        scale = Decimal(10000) if factor_id == "average_amount" else Decimal(1)
        passed = lower * scale <= value <= upper * scale
        unit = "万元" if factor_id == "average_amount" else "%"
        condition = f"{lower} ≤ 指标 ≤ {upper} {unit}"
    return FactorValue(
        value,
        condition,
        passed,
        "满足条件。" if passed else "数据充分，指标不满足配置条件。",
    )


class FactorRegistry:
    def __init__(self, directory: Path | None = None) -> None:
        definitions = [
            (
                "volume_ratio",
                "昨日成交量相对前 N 日均量",
                RatioParameters,
                lambda p: p["period"] + 1,
            ),
            (
                "cumulative_change",
                "截至昨日 N 日累计涨幅",
                PeriodThresholdParameters,
                lambda p: p["period"],
            ),
            ("yesterday_change", "昨日涨幅", ThresholdParameters, lambda p: 1),
            ("opening_change", "开盘涨幅", ThresholdParameters, lambda p: 0),
            ("ma_deviation", "调整后均线偏离", RangeParameters, lambda p: p["period"]),
            (
                "average_amount",
                "日均成交额",
                NonnegativeRangeParameters,
                lambda p: p["period"],
            ),
            (
                "range_amplitude",
                "调整后区间振幅",
                NonnegativeRangeParameters,
                lambda p: p["period"],
            ),
        ]
        self.definitions = {
            key: FactorDefinition(
                key,
                name,
                parameters,
                count,
                partial(builtin_value, key),
                key == "opening_change",
            )
            for key, name, parameters, count in definitions
        }

        self.failures: list[dict[str, str]] = []
        self._custom_ids: set[str] = set()
        if directory is not None and directory.is_dir():
            for path in sorted(directory.glob("*.py")):
                try:
                    namespace: dict[str, Any] = {
                        "__file__": str(path),
                        "__name__": f"trading_local_factor_{path.stem}",
                    }
                    exec(
                        compile(path.read_text(encoding="utf-8"), str(path), "exec"),
                        namespace,
                    )
                    definition = namespace["FACTOR"]
                    if (
                        not isinstance(definition, FactorDefinition)
                        or not re.fullmatch(r"[a-zA-Z0-9_.-]+", definition.factor_id)
                        or not definition.name
                        or not issubclass(definition.parameters, BaseModel)
                        or not callable(definition.required_history)
                        or not callable(definition.evaluate)
                    ):
                        raise ValueError
                    if (
                        definition.factor_id in self.definitions
                        or definition.factor_id in self._custom_ids
                    ):
                        if definition.factor_id in self._custom_ids:
                            self.definitions.pop(definition.factor_id, None)
                        raise ValueError
                    self.definitions[definition.factor_id] = definition
                    self._custom_ids.add(definition.factor_id)
                except Exception:
                    self.failures.append(
                        {
                            "file": path.name,
                            "message": "可信本地因子加载失败，引用它的股池不能买入。",
                        }
                    )

    def catalog(self) -> list[dict[str, Any]]:
        return [
            {
                "factor_id": definition.factor_id,
                "name": definition.name,
                "parameters": definition.parameters.model_json_schema(),
                "custom": definition.factor_id in self._custom_ids,
            }
            for definition in self.definitions.values()
        ]

    def validate(self, factors: list[FactorConfiguration]) -> None:
        errors = []
        seen = set()
        for index, factor in enumerate(factors):
            if factor.factor_id in seen or factor.factor_id not in self.definitions:
                errors.append(
                    {
                        "type": "value_error",
                        "loc": (index, "factor_id"),
                        "input": factor.factor_id,
                        "ctx": {
                            "error": ValueError("因子标识不存在、加载失败或重复。")
                        },
                    }
                )
            elif factor.enabled:
                try:
                    self.definitions[factor.factor_id].parameters.model_validate(
                        factor.parameters
                    )
                except ValidationError as exc:
                    errors.extend(
                        {**error, "loc": (index, "parameters", *error["loc"])}
                        for error in exc.errors()
                    )
            seen.add(factor.factor_id)
        if errors:
            raise ValidationError.from_exception_data(
                "FactorConfiguration", cast(list[InitErrorDetails], errors)
            )


class ScreeningService:
    def __init__(
        self,
        calendar: CalendarService,
        history: HistoryService,
        registry: FactorRegistry,
    ) -> None:
        self.calendar = calendar
        self.history = history
        self.registry = registry

    def screen(
        self,
        candidates: list[dict[str, Any]],
        factors: list[FactorConfiguration],
        trading_date: date,
    ) -> list[dict[str, Any]]:
        self.registry.validate(factors)
        enabled = [factor for factor in factors if factor.enabled]
        prepared = []
        for factor in enabled:
            definition = self.registry.definitions[factor.factor_id]
            parameters = definition.parameters.model_validate(
                factor.parameters
            ).model_dump()
            problem = None
            try:
                needed = definition.required_history(MappingProxyType(parameters))
                if type(needed) is not int or needed < 0 or needed > 10001:
                    raise ValueError
            except Exception:
                needed = 0
                problem = "因子数据需求声明异常或非法，本因子不可计算。"
            prepared.append((factor, definition, parameters, needed, problem))
        count = max((needed for _, _, _, needed, _ in prepared), default=0)
        window = self.calendar.history_window(count, trading_date) if count else None
        results = []
        for candidate in candidates:
            code = candidate["stock_code"]
            market = (
                "sh"
                if code.startswith("6")
                else "sz"
                if code.startswith(("0", "3"))
                else "bj"
            )
            try:
                history = (
                    self.history.for_dates(f"{market}.{code}", window.days)
                    if window and window.state == "valid"
                    else None
                )
            except SourceError as exc:
                history = HistoryResult(exc.code, message=str(exc))
            explanations = []
            for factor, definition, parameters, needed, problem in prepared:
                expected = window.days[-needed:] if needed and window else ()
                bars = (
                    tuple(bar for bar in history.bars if bar.day in expected)
                    if history
                    else ()
                )
                opening = candidate.get("open_rise", {})
                explanation = {
                    "factor_id": factor.factor_id,
                    "name": definition.name,
                    "parameters": factor.parameters,
                    "value": None,
                    "condition": "; ".join(
                        f"{key}={value}" for key, value in factor.parameters.items()
                    )
                    or "无参数条件。",
                    "status": "uncomputable",
                    "reason": "数据不足。",
                    "input_dates": [day.isoformat() for day in window.days[-needed:]]
                    if needed and window
                    else [candidate["trading_date"]],
                    "sources": sorted({bar.source for bar in bars}) or ["BaoStock"]
                    if needed
                    else [candidate["source"]],
                    "fetched_at": sorted({bar.fetched_at.isoformat() for bar in bars})
                    if needed
                    else [candidate["fetched_at"]],
                }
                try:
                    if problem:
                        raise ValueError(problem)
                    if candidate["trading_date"] != trading_date.isoformat():
                        raise ValueError("候选交易日期与本次交易日不符。")
                    if definition.needs_opening and (
                        opening.get("validity") != "valid"
                        or opening.get("unit") != "%"
                        or opening.get("reference") != "verified"
                        or opening.get("value") is None
                    ):
                        raise ValueError("开盘涨幅缺失或语义未验收。")
                    if needed:
                        expected = window.days[-needed:] if window else ()
                        bars = (
                            tuple(bar for bar in history.bars if bar.day in expected)
                            if history
                            else ()
                        )
                        if not expected or tuple(bar.day for bar in bars) != expected:
                            raise ValueError(
                                history.message
                                if history
                                else window.message
                                if window
                                else "历史窗口不足。"
                            )
                        if any(bar.tradestatus != "1" for bar in bars):
                            raise ValueError("窗口含停牌占位日线，相关因子不可计算。")
                    outcome = definition.evaluate(
                        FactorInputs(
                            code,
                            trading_date,
                            bars,
                            Decimal(str(opening["value"]))
                            if definition.needs_opening
                            else None,
                        ),
                        MappingProxyType(parameters),
                    )
                    if (
                        not isinstance(outcome, FactorValue)
                        or not isinstance(outcome.value, Decimal)
                        or not outcome.value.is_finite()
                        or type(outcome.passed) is not bool
                        or not outcome.condition
                        or not outcome.reason
                    ):
                        raise ValueError("因子返回非法结果。")
                    explanation.update(
                        value=str(outcome.value),
                        condition=outcome.condition,
                        status="passed" if outcome.passed else "rejected",
                        reason=outcome.reason,
                    )
                except Exception as exc:
                    explanation["reason"] = (
                        str(exc)
                        if isinstance(exc, ValueError)
                        else "因子计算异常，本股票不可计算。"
                    )
                explanations.append(explanation)
            results.append(
                {
                    "stock_code": code,
                    "status": "rejected"
                    if any(item["status"] == "rejected" for item in explanations)
                    else "uncomputable"
                    if any(item["status"] == "uncomputable" for item in explanations)
                    else "passed",
                    "factors": explanations,
                }
            )
        return results
