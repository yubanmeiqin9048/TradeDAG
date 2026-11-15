"""
七项内置因子：保留有效昨收、逐日除权调整、阈值边界及金额单位。
"""

from collections.abc import Mapping
from decimal import Decimal
from functools import partial

from contracts.errors import ContractViolation
from contracts.factors import FactorDefinition, FactorInputs, FactorRequirement, FactorValue
from contracts.market import DailyBar, DailyField

_THRESHOLD = {"volume_ratio", "cumulative_change", "yesterday_change", "opening_change"}
_PERIOD = {"volume_ratio", "cumulative_change", "ma_deviation", "average_amount", "range_amplitude"}


def _validate(factor_id: str, parameters: Mapping[str, Decimal]) -> None:
    expected = {"threshold"} if factor_id in _THRESHOLD else {"lower", "upper"}
    if factor_id in _PERIOD:
        expected.add("period")
    if set(parameters) != expected:
        raise ContractViolation("因子参数缺失或包含未知参数，无隐含默认值。")
    if "period" in parameters:
        period = parameters["period"]
        if period != period.to_integral_value() or not 1 <= period <= 10000:
            raise ContractViolation("period：必须为 1 至 10000 的整数交易日数。")
    if factor_id == "volume_ratio" and parameters["threshold"] < 0:
        raise ContractViolation("threshold：量比阈值不能为负。")
    if "lower" in parameters:
        if parameters["lower"] > parameters["upper"]:
            raise ContractViolation("因子区间下限不能大于上限。")
        if factor_id in {"average_amount", "range_amplitude"} and parameters["lower"] < 0:
            raise ContractViolation("金额或振幅区间不能为负。")


def _requirements(factor_id: str, parameters: Mapping[str, Decimal]) -> FactorRequirement:
    count = int(parameters["period"]) if factor_id in _PERIOD else 1
    fields = (DailyField.CLOSE, DailyField.PRECLOSE)
    if factor_id == "opening_change":
        return FactorRequirement(0, opening=True)
    if factor_id == "volume_ratio":
        count += 1
        fields = (DailyField.VOLUME,)
    elif factor_id == "average_amount":
        fields = (DailyField.AMOUNT,)
    elif factor_id == "range_amplitude":
        fields += (DailyField.HIGH, DailyField.LOW)
    return FactorRequirement(count, (*fields, DailyField.TRADING))


def _number(bar: DailyBar, field: DailyField) -> Decimal:
    value = bar.get(field).value
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError("历史字段缺失、冲突或非有限。")
    return value


def _evaluate(factor_id: str, inputs: FactorInputs, parameters: Mapping[str, Decimal]) -> FactorValue:
    bars = inputs.history
    if factor_id == "volume_ratio":
        mean = sum((_number(bar, DailyField.VOLUME) for bar in bars[:-1]), Decimal(0)) / parameters["period"]
        if mean == 0:
            raise ValueError("前 N 日均量为零，量比不可计算。")
        value = _number(bars[-1], DailyField.VOLUME) / mean
    elif factor_id == "cumulative_change":
        multiple = Decimal(1)
        for bar in bars:
            multiple *= _number(bar, DailyField.CLOSE) / _number(bar, DailyField.PRECLOSE)
        value = (multiple - 1) * 100
    elif factor_id == "yesterday_change":
        value = (_number(bars[-1], DailyField.CLOSE) / _number(bars[-1], DailyField.PRECLOSE) - 1) * 100
    elif factor_id == "opening_change":
        if inputs.opening_change is None:
            raise ValueError("统一行情开盘涨幅缺失或无效。")
        value = inputs.opening_change
    elif factor_id == "average_amount":
        value = sum((_number(bar, DailyField.AMOUNT) for bar in bars), Decimal(0)) / len(bars)
    else:
        adjusted = []
        coefficient = Decimal(1)
        for index in range(len(bars) - 1, -1, -1):
            bar = bars[index]
            close = _number(bar, DailyField.CLOSE) * coefficient
            high = _number(bar, DailyField.HIGH) * coefficient if factor_id == "range_amplitude" else close
            low = _number(bar, DailyField.LOW) * coefficient if factor_id == "range_amplitude" else close
            adjusted.append((close, high, low))
            if index:
                coefficient *= _number(bar, DailyField.PRECLOSE) / _number(bars[index - 1], DailyField.CLOSE)
        if factor_id == "ma_deviation":
            value = (adjusted[0][0] / (sum((item[0] for item in adjusted), Decimal(0)) / len(adjusted)) - 1) * 100
        else:
            low = min(item[2] for item in adjusted)
            value = (max(item[1] for item in adjusted) - low) / low * 100
    if "threshold" in parameters:
        threshold = parameters["threshold"]
        minimum = factor_id in {"volume_ratio", "cumulative_change"}
        passed = value >= threshold if minimum else value <= threshold
        unit = " 倍" if factor_id == "volume_ratio" else "%"
        condition = f"指标 {'≥' if minimum else '≤'} {threshold}{unit}"
    else:
        lower, upper = parameters["lower"], parameters["upper"]
        scale = Decimal(10000) if factor_id == "average_amount" else Decimal(1)
        passed = lower * scale <= value <= upper * scale
        unit = "万元" if factor_id == "average_amount" else "%"
        condition = f"{lower} ≤ 指标 ≤ {upper} {unit}"
    return FactorValue(value, condition, passed, "满足条件。" if passed else "数据充分，指标不满足配置条件。")


def definitions() -> tuple[FactorDefinition, ...]:
    """
    返回七项同合同定义；参数和需求均由显式股池配置决定。
    """
    return tuple(
        FactorDefinition(
            key,
            name,
            partial(_validate, key),
            partial(_requirements, key),
            partial(_evaluate, key),
            tuple(
                (parameter, "integer" if parameter == "period" else "number", title)
                for parameter, title in (
                    ("period", "交易日数"),
                    ("threshold", "阈值"),
                    ("lower", "区间下限"),
                    ("upper", "区间上限"),
                )
                if parameter == "period"
                and key in _PERIOD
                or parameter == "threshold"
                and key in _THRESHOLD
                or parameter in ("lower", "upper")
                and key not in _THRESHOLD
            ),
        )
        for key, name in (
            ("volume_ratio", "昨日成交量相对前 N 日均量"),
            ("cumulative_change", "截至昨日 N 日累计涨幅"),
            ("yesterday_change", "昨日涨幅"),
            ("opening_change", "开盘涨幅"),
            ("ma_deviation", "调整后均线偏离"),
            ("average_amount", "日均成交额"),
            ("range_amplitude", "调整后区间振幅"),
        )
    )
