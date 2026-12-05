"""
平铺测试共享的工作流夹具，仅在用例显式请求时创建服务。
"""

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, create_autospec

import pytest

from contracts.common import Clock
from contracts.data import MarketData, SourceResult, Sources, Strategy
from contracts.execution import Execution
from contracts.formulas import Formulas
from contracts.ledger import Ledger
from market import source_store
from scheduler.service import WorkflowService
from scheduler.store import create_tables
from storage.workbench import WorkbenchDatabase
from tests.market_fake import configure_batches


@pytest.fixture
def workflow_setup(
    tmp_path: Path,
) -> Iterator[tuple[WorkflowService, WorkbenchDatabase, Mock, Mock, Mock, Mock, Mock, Mock]]:
    """
    提供独立数据库和依赖替身，测试结束后关闭工作流服务。
    """
    db = WorkbenchDatabase.initialize(tmp_path / "db")
    with db.write() as tx:
        create_tables(tx)
        source_store.create_tables(tx)
    sources, market, formulas, ledger, execution, clock = (
        create_autospec(t, instance=True) for t in (Sources, MarketData, Formulas, Ledger, Execution, Clock)
    )
    clock.now.return_value = datetime(2026, 11, 20, 9, 27, tzinfo=timezone(timedelta(hours=8)))
    sources.strategies.return_value = tuple(
        Strategy(k, k) for k in ["first", "a", "b", "s", "wait", "once", "late", "fast", "slow", "observer"]
    )
    sources.candidates.side_effect = lambda s, d, deadline: SourceResult(
        s, d, "ready", (), clock.now(), deadline, snapshot_id=f"source-{s}"
    )
    market.trading_day.return_value = "open"
    market.cached_name.return_value = None
    configure_batches(market)
    service = WorkflowService(db, sources, market, formulas, ledger, execution, clock)
    yield service, db, sources, market, formulas, ledger, execution, clock
    service.close()
