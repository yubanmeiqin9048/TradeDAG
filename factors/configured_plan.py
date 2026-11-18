"""
用普通 Python 明确表达现有可配置方案的阈值、开盘排序及未决处置。
"""

from dataclasses import replace
from decimal import Decimal

from contracts.configuration import FactorConfiguration, PoolConfiguration, SelectionIdentity
from contracts.errors import ContractViolation
from contracts.factors import CandidateScreening, FactorResult, FactorVerdict, SelectionDecision, SelectionRun

PLAN_ID = "configured"
PLAN_VERSION = "1"
PLAN_NAME = "按当前筛选配置"
PLAN_RULES = (
    "按保存的因子条件依次筛选；条件包含等号，已淘汰证券不再计算。",
    "未决数据仍可能影响入选或排序时整轮阻断。",
    "按明确保存的顺序排序；开盘同分保留来源先后，不截取。",
)
_MINIMUM = {"volume_ratio", "cumulative_change"}
_MAXIMUM = {"opening_change", "yesterday_change"}
_RANGES = {"average_amount", "ma_deviation", "range_amplitude"}
_SORT_STEP = "开盘涨幅排序"


def parameters_for_metric(config: FactorConfiguration) -> dict[str, Decimal]:
    """
    验证方案条件并只交给内置因子计算所需的参数；可信本地因子只计算数值。
    """
    key, parameters = config.factor_id, dict(config.parameters)
    if key in _MINIMUM | _MAXIMUM:
        threshold = parameters.pop("threshold", None)
        if threshold is None or key == "volume_ratio" and threshold < 0:
            raise ContractViolation("阈值无效。", fields=("threshold",))
    elif key in _RANGES:
        lower, upper = parameters.pop("lower", None), parameters.pop("upper", None)
        if lower is None or upper is None or lower > upper or key != "ma_deviation" and lower < 0:
            raise ContractViolation("闭区间无效。", fields=("lower", "upper"))
    return parameters


def _compare(config: FactorConfiguration, result: FactorResult) -> FactorResult:
    value = result.value
    if value is None:
        return replace(result, parameters=config.parameters)
    key, parameters = config.factor_id, dict(config.parameters)
    if key in _MINIMUM | _MAXIMUM:
        minimum = key in _MINIMUM
        threshold = parameters["threshold"]
        passed = value >= threshold if minimum else value <= threshold
        unit = " 倍" if key == "volume_ratio" else "%"
        condition = f"指标 {'≥' if minimum else '≤'} {threshold}{unit}"
    elif key in _RANGES:
        lower, upper = parameters["lower"], parameters["upper"]
        scale = Decimal(10000) if key == "average_amount" else Decimal(1)
        passed = lower * scale <= value <= upper * scale
        unit = "万元" if key == "average_amount" else "%"
        condition = f"{lower} ≤ 指标 ≤ {upper} {unit}"
    else:
        return result
    return replace(
        result,
        parameters=config.parameters,
        verdict=FactorVerdict.PASS if passed else FactorVerdict.REJECT,
        comparison=condition,
        reason="满足条件。" if passed else "数据充分，指标不满足配置条件。",
    )


def identity(config: PoolConfiguration | None, digest: str) -> SelectionIdentity:
    """
    固定所用的内置方案及其规则；数值条件另随股池快照保存。
    """
    return SelectionIdentity(
        PLAN_ID, PLAN_VERSION, (*PLAN_RULES, f"排序：{config.sort if config else 'source'}"), digest
    )


def select(
    run: SelectionRun, enabled: tuple[FactorConfiguration, ...], sort: str, *, legacy: bool
) -> SelectionDecision:
    """
    保留现有显式条件，完成前置筛选后取得必要排序指标，缺值时保留审计。
    """
    audit: list[CandidateScreening] = []
    for stock in run.candidates:
        verdict = FactorVerdict.PASS
        factors: list[FactorResult] = []
        for config in enabled:
            if verdict == FactorVerdict.REJECT and not legacy:
                factors.append(
                    FactorResult(
                        config.factor_id,
                        FactorVerdict.NOT_RUN,
                        None,
                        config.parameters,
                        "",
                        "前置条件已淘汰。",
                        (),
                        step=config.factor_id,
                    )
                )
                continue
            metric = run.measure(
                stock, config.factor_id, config.factor_id, tuple(parameters_for_metric(config).items())
            )
            result = _compare(config, metric)
            factors.append(result)
            if result.verdict == FactorVerdict.REJECT or (
                verdict == FactorVerdict.PASS and result.verdict == FactorVerdict.UNCOMPUTABLE
            ):
                verdict = result.verdict
        audit.append(
            CandidateScreening(
                stock.security,
                verdict,
                tuple(factors),
                {
                    FactorVerdict.PASS: "满足筛选条件。",
                    FactorVerdict.REJECT: "不满足筛选条件。",
                    FactorVerdict.UNCOMPUTABLE: "筛选所需指标不可计算。",
                }[verdict],
            )
        )
    if legacy:
        return SelectionDecision((), tuple(audit))
    if sort != "source":
        for index, stock in enumerate(run.candidates):
            row = audit[index]
            metric = (
                run.measure(stock, _SORT_STEP, "opening_change", ())
                if row.verdict == FactorVerdict.PASS
                else FactorResult(
                    "opening_change", FactorVerdict.NOT_RUN, None, (), "", "尚未通过前置筛选。", (), step=_SORT_STEP
                )
            )
            audit[index] = replace(
                row,
                factors=(*row.factors, metric),
                verdict=FactorVerdict.UNCOMPUTABLE if metric.verdict == FactorVerdict.UNCOMPUTABLE else row.verdict,
                score=metric.value,
                reason=metric.reason if metric.verdict == FactorVerdict.UNCOMPUTABLE else row.reason,
            )
    if any(row.verdict == FactorVerdict.UNCOMPUTABLE for row in audit):
        return SelectionDecision((), tuple(audit), "必要指标尚未确认，可能影响入选或次序，本轮不交付买入候选。")
    ranked = [row for row in audit if row.verdict == FactorVerdict.PASS]
    if sort != "source":
        ranked.sort(
            key=lambda row: row.score if row.score is not None else Decimal(0), reverse=sort == "open_rise_desc"
        )
    ordered = tuple(row.security for row in ranked)
    ranks = {security: rank for rank, security in enumerate(ordered, 1)}
    return SelectionDecision(ordered, tuple(replace(row, rank=ranks.get(row.security)) for row in audit))
