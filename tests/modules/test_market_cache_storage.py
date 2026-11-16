"""
独立缓存与额度事务、版本身份及错误现场保留的公开存储测试。
"""

import sqlite3
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from contracts.common import Deadline, Exchange
from contracts.errors import StorageUnavailable
from contracts.market import CalendarRequest
from contracts.portfolio import Ledger
from contracts.storage import CommitOutcome
from market.adapters.baostock import BaoStockAdapter
from market.adapters.eltdx import EltdxAdapter
from market.service import MarketService
from storage.config import DATABASE_VERSION
from storage.sqlite.repositories import SQLiteStorage
from tests.fakes.scenario import Scenario
from tests.fakes.sqlite import CommitFaults
from tests.modules.market.test_calendar import CalendarBao, EmptyTdx
from tests.modules.market.test_history import Clock


@pytest.mark.parametrize("relabelled", [False, True])
def test_db8_is_preserved_and_rejected_including_relabelled_pair(tmp_path: Path, relabelled: bool) -> None:
    scenario = Scenario()
    SQLiteStorage.initialize(tmp_path, scenario.snapshot, Ledger(scenario.snapshot.budget)).close()
    configuration = tmp_path / "config.toml"
    database = tmp_path / "trading.sqlite3"
    if not relabelled:
        configuration.write_text(
            configuration.read_text(encoding="utf-8").replace(
                f"database_version = {DATABASE_VERSION}", "database_version = 8"
            ),
            encoding="utf-8",
        )
    with sqlite3.connect(database) as connection:
        if not relabelled:
            connection.execute("UPDATE database_identity SET database_version=8")
        connection.execute("DROP TABLE market_cache")
        connection.execute("DROP TABLE baostock_quota")
    before = configuration.read_bytes(), database.read_bytes()
    with pytest.raises(StorageUnavailable, match="保留原目录.*重新初始化"):
        SQLiteStorage.open(tmp_path)
    assert (configuration.read_bytes(), database.read_bytes()) == before


@pytest.mark.parametrize(
    "outcome,persist", [(CommitOutcome.FAILED, False), (CommitOutcome.UNKNOWN, False), (CommitOutcome.UNKNOWN, True)]
)
def test_quota_commit_failure_prevents_sdk_request(tmp_path: Path, outcome: CommitOutcome, persist: bool) -> None:
    class SDK(CalendarBao):
        requests = 0

        def query_trade_dates(self, start_date: str, end_date: str):
            self.requests += 1
            return super().query_trade_dates(start_date, end_date)

    scenario = Scenario()
    faults = CommitFaults()
    with faults.connection_patch():
        storage = SQLiteStorage.initialize(tmp_path, scenario.snapshot, Ledger(scenario.snapshot.budget))
        sdk, clock = SDK(), Clock()
        try:
            faults.fail_next_commit(outcome, persist=persist)
            result = BaoStockAdapter(sdk, clock, quota=storage).calendar(
                date(2026, 11, 13), date(2026, 11, 15), Deadline(110)
            )
            assert result.days == () and result.issues[0].code == "source_failure"
            assert sdk.requests == 0
        finally:
            storage.close()


def test_market_cache_commits_without_committing_business_transaction(tmp_path: Path) -> None:
    scenario = Scenario()
    storage = SQLiteStorage.initialize(tmp_path, scenario.snapshot, Ledger(scenario.snapshot.budget))
    clock = Clock()
    result = MarketService(EltdxAdapter(EmptyTdx(), clock), BaoStockAdapter(CalendarBao(), clock), clock).calendar(
        CalendarRequest(Exchange.SH, date(2026, 11, 13), date(2026, 11, 15)), Deadline(110)
    )
    original = storage.get_ledger()
    try:
        with storage.transaction() as transaction:
            transaction.put_ledger(replace(original, cash=original.cash - 1))
            storage.put_calendar_cache(result)
        assert storage.get_ledger() == original
        assert storage.read_market_cache().calendars == (result,)
    finally:
        storage.close()


@pytest.mark.parametrize(
    "fault", ["cache_payload", "cache_key", "cache_kind", "quota_negative", "quota_over_limit", "quota_date"]
)
def test_invalid_retention_records_are_rejected_without_changing_files(tmp_path: Path, fault: str) -> None:
    scenario = Scenario()
    storage = SQLiteStorage.initialize(tmp_path, scenario.snapshot, Ledger(scenario.snapshot.budget))
    clock = Clock()
    market = MarketService(
        EltdxAdapter(EmptyTdx(), clock),
        BaoStockAdapter(CalendarBao(), clock),
        clock,
        cache_reader=storage,
        cache_writer=storage,
    )
    market.calendar(CalendarRequest(Exchange.SH, date(2026, 11, 13), date(2026, 11, 15)), Deadline(110))
    storage.consume_baostock_quota(date(2026, 11, 16))
    storage.close()
    database = tmp_path / "trading.sqlite3"
    with sqlite3.connect(database) as connection:
        if fault == "cache_payload":
            connection.execute("UPDATE market_cache SET payload='{}' WHERE kind='calendar'")
        elif fault == "cache_key":
            connection.execute("UPDATE market_cache SET cache_key='wrong' WHERE kind='calendar'")
        elif fault == "cache_kind":
            connection.execute("UPDATE market_cache SET kind='unknown' WHERE kind='calendar'")
        elif fault == "quota_date":
            connection.execute("UPDATE baostock_quota SET day='2026-99-99'")
        else:
            connection.execute("UPDATE baostock_quota SET requests=?", (-1 if fault == "quota_negative" else 50001,))
    before = database.read_bytes(), (tmp_path / "config.toml").read_bytes()
    with pytest.raises(StorageUnavailable, match="保留原目录.*重新初始化"):
        SQLiteStorage.open(tmp_path)
    assert (database.read_bytes(), (tmp_path / "config.toml").read_bytes()) == before


@pytest.mark.parametrize(
    "outcome,persist", [(CommitOutcome.FAILED, False), (CommitOutcome.UNKNOWN, False), (CommitOutcome.UNKNOWN, True)]
)
def test_cache_commit_failure_is_not_reported_as_success(tmp_path: Path, outcome: CommitOutcome, persist: bool) -> None:
    scenario = Scenario()
    faults = CommitFaults()
    with faults.connection_patch():
        storage = SQLiteStorage.initialize(tmp_path, scenario.snapshot, Ledger(scenario.snapshot.budget))
        clock = Clock()
        try:
            market = MarketService(
                EltdxAdapter(EmptyTdx(), clock),
                BaoStockAdapter(CalendarBao(), clock),
                clock,
                cache_reader=storage,
                cache_writer=storage,
            )
            faults.fail_next_commit(outcome, persist=persist)
            with pytest.raises(StorageUnavailable, match="缓存提交失败或无法确认"):
                market.calendar(CalendarRequest(Exchange.SH, date(2026, 11, 13), date(2026, 11, 15)), Deadline(110))
            assert bool(storage.read_market_cache().calendars) is persist
        finally:
            storage.close()


def test_db9_identity_header_accepts_segmented_local_configuration(tmp_path: Path) -> None:
    scenario = Scenario()
    SQLiteStorage.initialize(tmp_path, scenario.snapshot, Ledger(scenario.snapshot.budget)).close()
    configuration = tmp_path / "config.toml"
    header = configuration.read_text(encoding="utf-8")
    configuration.write_text(
        header
        + '\n[program]\nmode = "simulation"\noperation_timeout_seconds = 5\n[storage]\nimplementation = "sqlite"\n[market]\nimplementation = "eltdx_baostock"\n',
        encoding="utf-8",
    )
    storage = SQLiteStorage.open(tmp_path)
    try:
        assert storage.get_ledger().cash == scenario.snapshot.budget
    finally:
        storage.close()
    configuration.write_text(
        configuration.read_text(encoding="utf-8").replace(
            f"database_version = {DATABASE_VERSION}", "database_version = 8"
        ),
        encoding="utf-8",
    )
    before = configuration.read_bytes(), (tmp_path / "trading.sqlite3").read_bytes()
    with pytest.raises(StorageUnavailable, match="重新初始化"):
        SQLiteStorage.open(tmp_path)
    assert (configuration.read_bytes(), (tmp_path / "trading.sqlite3").read_bytes()) == before
