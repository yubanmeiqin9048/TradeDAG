from datetime import date, timedelta

import pytest
from trading.market_data import CalendarSession


class OfflineMarketSource:
    def query_trade_dates(self, start: date, end: date) -> list[CalendarSession]:
        return [
            CalendarSession(start + timedelta(days=i), False)
            for i in range((end - start).days + 1)
        ]

    def query_history(self, code: str, start: date, end: date) -> list[dict[str, str]]:
        return []

    def close(self) -> None:
        pass


@pytest.fixture
def market_source() -> OfflineMarketSource:
    return OfflineMarketSource()
