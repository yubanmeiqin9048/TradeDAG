from __future__ import annotations

from datetime import datetime
from unittest.mock import Mock

from tradedag_sdk import History, InputSpec, Problem, Quote, Rejected, Security, SecurityFacts


def configure_batches(market: Mock) -> None:

    def quotes(
        securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...]
    ) -> dict[Security, Quote | Problem]:
        del fields
        result: dict[Security, Quote | Problem] = {}
        for security in securities:
            try:
                result[security] = market.quote(security, deadline)
            except Rejected as exc:
                if exc.problem.code not in {"missing_input", "expired"} or exc.problem.subject != security:
                    raise
                result[security] = exc.problem
        return result

    def facts(
        securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...]
    ) -> dict[Security, SecurityFacts | Problem]:
        result: dict[Security, SecurityFacts | Problem] = {}
        for security in securities:
            try:
                result[security] = (
                    market.facts(security, deadline, financial=True)
                    if set(fields) & {"circulating_shares", "total_shares"}
                    else market.facts(security, deadline)
                )
            except Rejected as exc:
                if exc.problem.code not in {"missing_input", "expired"} or exc.problem.subject != security:
                    raise
                result[security] = exc.problem
        return result

    def histories(
        securities: tuple[Security, ...],
        spec: InputSpec,
        as_of: datetime,
        deadline: datetime,
        *,
        refresh: bool = False,
    ) -> dict[Security, History | Problem]:
        result: dict[Security, History | Problem] = {}
        for security in securities:
            try:
                result[security] = (
                    market.history(security, spec, as_of, deadline, refresh=True)
                    if refresh
                    else market.history(security, spec, as_of, deadline)
                )
            except Rejected as exc:
                if exc.problem.code not in {"missing_input", "history_short", "unsupported", "expired"} and not (
                    exc.problem.code == "read_failed" and exc.problem.subject == security
                ):
                    raise
                result[security] = exc.problem
        return result

    market.quote_many.side_effect = quotes
    market.facts_many.side_effect = facts
    market.history_many.side_effect = histories
