from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tradedag_sdk.sources import ObservedMember, SourceObservation, SourceStrategy

from tests.support.memory_uow import MemoryUnitOfWork
from tradedag.http.routes.sources import router
from tradedag.kernel.types import Security
from tradedag.sources.publication import SourcePublicationService

BJ = timezone(timedelta(hours=8))
START = datetime(2026, 11, 20, 9, 27, tzinfo=BJ)
END = START + timedelta(minutes=3)
STOCK = Security("SZ", "000001")


class Clock:
    def __init__(self) -> None:
        self.at = START

    def now(self) -> datetime:
        return self.at

    def monotonic(self) -> float:
        return (self.at - START).total_seconds()


class _CatalogOnlyReader:
    def strategies(self) -> tuple[SourceStrategy, ...]:
        return (
            SourceStrategy("alpha", "策略甲"),
            SourceStrategy("beta", "策略乙"),
        )

    def read(
        self,
        strategy_id: str,
        trading_date: date,
        as_of: datetime,
        deadline: datetime,
        *,
        observed: tuple[ObservedMember, ...] = (),
    ) -> SourceObservation:
        del strategy_id, trading_date, as_of, deadline, observed
        pytest.fail("目录查询不应触发来源读取")


def test_strategy_route_lists_catalog_without_triggering_reads() -> None:
    db = MemoryUnitOfWork()
    sources = SourcePublicationService(
        Clock(),
        db,
        _CatalogOnlyReader(),
        plugin_id="fake_source",
        plugin_name="替身来源",
        context="ctx-catalog",
    )
    app = FastAPI()
    app.state.sources = sources
    app.include_router(router)
    try:
        with TestClient(app) as client:
            groups = client.get("/api/workbench/strategies").json()
            assert groups == [
                {
                    "plugin_id": "fake_source",
                    "plugin_name": "替身来源",
                    "available": True,
                    "reason": None,
                    "strategies": [
                        {"plugin_id": "fake_source", "strategy_id": "alpha", "name": "策略甲", "point_in_time": True},
                        {"plugin_id": "fake_source", "strategy_id": "beta", "name": "策略乙", "point_in_time": True},
                    ],
                }
            ]
    finally:
        sources.close()
        db.close()
