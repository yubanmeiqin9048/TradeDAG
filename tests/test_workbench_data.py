"""
工作台数据测试共用模拟时钟、样例证券与策略目录路由验证；不连接外部服务。
"""

from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from contracts.common import Security
from market import source_store
from market.api import router
from market.source_reader import ObservedMember, SourceObservation, SourceStrategy
from market.source_service import SourcePublicationService
from tests.memory_uow import MemoryUnitOfWork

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
        deadline: datetime,
        *,
        observed: tuple[ObservedMember, ...] = (),
    ) -> SourceObservation:
        pytest.fail("目录查询不应触发来源读取")


def test_strategy_route_lists_catalog_without_triggering_reads() -> None:
    db = MemoryUnitOfWork(source_store.create_tables, include_account_state=False)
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
                        {"plugin_id": "fake_source", "strategy_id": "alpha", "name": "策略甲"},
                        {"plugin_id": "fake_source", "strategy_id": "beta", "name": "策略乙"},
                    ],
                }
            ]
    finally:
        sources.close()
        db.close()
