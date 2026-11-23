from datetime import datetime, timedelta, timezone
from unittest.mock import create_autospec

import pytest

from contracts.common import Clock
from contracts.workbench.data import MarketData, SourceResult, Sources, Strategy
from contracts.workbench.execution import Execution
from contracts.workbench.formulas import Formulas
from contracts.workbench.ledger import Ledger
from scheduler.workbench.service import WorkflowService
from scheduler.workbench.store import create_tables
from storage.workbench import WorkbenchDatabase


@pytest.fixture
def setup(tmp_path):
    db = WorkbenchDatabase.initialize(tmp_path / "db")
    with db.write() as tx:
        create_tables(tx)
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
    service = WorkflowService(db, sources, market, formulas, ledger, execution, clock)
    yield service, db, sources, market, formulas, ledger, execution, clock
    service.close()
