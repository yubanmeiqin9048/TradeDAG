"""
平铺测试共享的工作流夹具，仅在用例显式请求时创建服务。
"""

from collections.abc import Iterator
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, create_autospec

import pytest

from contracts.common import Clock
from contracts.data import MarketData
from contracts.execution import Execution
from contracts.formulas import Formulas
from contracts.ledger import Ledger
from contracts.runtime import UnitOfWork
from contracts.sources import SourceResult, Sources, Strategy
from scheduler.service import WorkflowService
from storage.database import WorkbenchDatabase
from tests.market_fake import configure_batches
from tests.memory_uow import MemoryUnitOfWork


def _build_workflow_setup(
    db: UnitOfWork,
) -> tuple[WorkflowService, UnitOfWork, Mock, Mock, Mock, Mock, Mock, Mock]:
    sources, market, formulas, ledger, execution, clock = (
        create_autospec(t, instance=True) for t in (Sources, MarketData, Formulas, Ledger, Execution, Clock)
    )
    clock.now.return_value = datetime(2026, 11, 20, 9, 27, tzinfo=timezone(timedelta(hours=8)))
    sources.strategies.return_value = tuple(
        Strategy("niulai", k, k) for k in ["first", "a", "b", "s", "wait", "once", "late", "fast", "slow", "observer"]
    )
    sources.candidates.side_effect = lambda p, s, d, deadline: SourceResult(
        p, s, d, "ready", (), clock.now(), deadline, snapshot_id=f"source-{p}-{s}"
    )
    market.trading_day.return_value = "open"
    market.cached_name.return_value = None
    configure_batches(market)
    service = WorkflowService(db, sources, market, formulas, ledger, execution, clock)
    return service, db, sources, market, formulas, ledger, execution, clock


@pytest.fixture
def workflow_setup() -> Iterator[tuple[WorkflowService, UnitOfWork, Mock, Mock, Mock, Mock, Mock, Mock]]:
    """
    提供纯内存 SQLite 工作单元和依赖替身，避免单元测试落盘；测试结束后关闭服务与连接。
    """
    db = MemoryUnitOfWork()
    bundle = _build_workflow_setup(db)
    try:
        yield bundle
    finally:
        bundle[0].close()
        db.close()


@pytest.fixture
def disk_workflow_setup(
    tmp_path: Path,
) -> Iterator[tuple[WorkflowService, WorkbenchDatabase, Mock, Mock, Mock, Mock, Mock, Mock]]:
    """
    仅用于验证重开持久化与恢复的独立磁盘数据库夹具。
    """
    db = replace(WorkbenchDatabase.initialize(tmp_path / "db"), synchronous="OFF")
    service, _, sources, market, formulas, ledger, execution, clock = _build_workflow_setup(db)
    try:
        yield service, db, sources, market, formulas, ledger, execution, clock
    finally:
        service.close()


@pytest.fixture
def local_sessions(monkeypatch: pytest.MonkeyPatch) -> tuple[date, ...]:
    """
    用离线快照替换新浪下载，避免日历测试依赖真实网络。
    """
    from market import calendar
    from tests.xshg_snapshot import SESSIONS

    monkeypatch.setattr(calendar, "_sessions", lambda: SESSIONS)
    return SESSIONS
