"""
比较发送前已重验的选股事实；不改写持久审计中的原始行情证据。
"""

from contracts.factors import FactorResult, ScreeningResult


def _basis(result: FactorResult) -> tuple:
    opening = result.opening
    calendar = result.calendar
    return (
        result.factor_id,
        result.step,
        result.parameters,
        result.verdict,
        result.value,
        result.basis,
        result.input_dates,
        tuple((item.source_id, item.trading_date, item.version, item.valid) for item in result.evidence),
        (
            opening.request,
            opening.status,
            opening.percent,
            tuple(
                (
                    field.field,
                    field.value,
                    field.usable,
                    field.observations,
                    frozenset(
                        (item.source_id, item.trading_date, item.sdk_version, item.date_basis, item.opening_formed)
                        for item in field.evidence
                    ),
                )
                for field in (opening.opening, opening.preclose)
            ),
        )
        if opening
        else None,
        tuple(
            (
                bar.security,
                bar.trading_date,
                tuple(
                    (
                        field.field,
                        field.value,
                        field.observations,
                        frozenset(
                            (item.source_id, item.trading_date, item.sdk_version, item.date_basis)
                            for item in field.evidence
                        ),
                    )
                    for field in bar.fields
                ),
            )
            for bar in result.history
        ),
        (
            calendar.request,
            calendar.status,
            tuple(
                (day.trading_date, day.is_trading_day, day.status, frozenset(item.source_id for item in day.evidence))
                for day in calendar.days
            ),
        )
        if calendar
        else None,
    )


def same_selection_basis(original: ScreeningResult, reviewed: ScreeningResult) -> bool:
    """
    每股的处置、排名和实际输入必须一致；刷新编号和获取时刻允许变化。
    """

    def basis(result: ScreeningResult) -> tuple:
        return (
            result.context,
            result.ordered,
            result.blocked_reason,
            tuple(
                (row.security, row.verdict, row.reason, row.score, row.rank, tuple(map(_basis, row.factors)))
                for row in result.candidates
            ),
        )

    return not reviewed.blocked_reason and basis(original) == basis(reviewed)
