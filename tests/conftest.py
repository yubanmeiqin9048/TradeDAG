from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, create_autospec

import pytest

from tests.support.market_fake import configure_batches
from tests.support.memory_uow import MemoryUnitOfWork
from tests.support.xshg_snapshot import SESSIONS
from tradedag.formula.models import Formulas
from tradedag.kernel import calendar
from tradedag.kernel.tx import UnitOfWork
from tradedag.kernel.types import Clock
from tradedag.market.models import MarketData
from tradedag.platform.db import WorkbenchDatabase
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.sources.models import SourceResult, Sources, Strategy
from tradedag.trading.models import Execution, Ledger
from tradedag.workflow.service import WorkflowService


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
        p, s, d, "complete", (), clock.now(), deadline, snapshot_id=f"source-{p}-{s}"
    )
    market.trading_day.return_value = "open"
    market.cached_name.return_value = None
    ledger.day_start_positions.return_value = {}
    execution.open_orders_in_tx.return_value = ()
    execution.trade_fills_in_tx.return_value = ()
    configure_batches(market)
    service = WorkflowService(db, sources, market, formulas, ledger, execution, clock)
    return service, db, sources, market, formulas, ledger, execution, clock


@pytest.fixture
def workflow_setup() -> Iterator[tuple[WorkflowService, UnitOfWork, Mock, Mock, Mock, Mock, Mock, Mock]]:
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
    db = replace(WorkbenchDatabase.initialize(tmp_path / "db", components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    service, _, sources, market, formulas, ledger, execution, clock = _build_workflow_setup(db)
    try:
        yield service, db, sources, market, formulas, ledger, execution, clock
    finally:
        service.close()


@pytest.fixture
def local_sessions(monkeypatch: pytest.MonkeyPatch) -> tuple[date, ...]:
    monkeypatch.setattr(calendar, "_sessions", lambda: SESSIONS)
    return SESSIONS
