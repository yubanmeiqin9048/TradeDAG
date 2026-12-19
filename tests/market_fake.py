from datetime import datetime
from unittest.mock import Mock

from contracts.common import Problem, Rejected, Security
from contracts.data import Quote, SecurityFacts


def configure_batches(market: Mock) -> None:

    def quotes(
        securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...]
    ) -> dict[Security, Quote | Problem]:
        result = {}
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
        result = {}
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

    market.quote_many.side_effect = quotes
    market.facts_many.side_effect = facts
