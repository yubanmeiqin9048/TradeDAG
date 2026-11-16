"""
经类型化验收存储入口验证提交、重开、幂等和冲突，不读取 ORM。
"""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from acceptance.service import AcceptanceService
from contracts.errors import RequestConflict
from contracts.portfolio import Ledger
from contracts.storage import CommitOutcome
from storage.sqlite.repositories import SQLiteStorage
from tests.fakes.scenario import Scenario
from tests.modules.test_acceptance import acceptance_fixture


def test_acceptance_records_commit_reopen_and_preserve_http_fields_and_typed_scope(tmp_path: Path) -> None:
    scenario = Scenario()
    storage = SQLiteStorage.initialize(tmp_path, scenario.snapshot, Ledger(Decimal(10000)))
    source, request = acceptance_fixture()
    service = AcceptanceService(storage)
    try:
        for record in source.records():
            service.record(record, storage)
        assert service.evaluate(request).allowed
        record = source.records()[0]
        service.record(record, storage)
        with pytest.raises(RequestConflict):
            service.record(replace(record, notes="不能覆盖原证据"), storage)
    finally:
        storage.close()
    storage = SQLiteStorage.open(tmp_path)
    try:
        reopened = AcceptanceService(storage)
        assert reopened.records() == source.records()
        assert reopened.evaluate(request).allowed
        with storage.acceptance_transaction() as transaction:
            transaction.put_acceptance_record(replace(record, evidence_id="rolled-back"))
        assert reopened.records() == source.records()
        with storage.acceptance_transaction() as transaction:
            transaction.put_acceptance_record(replace(record, evidence_id="committed"))
            assert transaction.commit() == CommitOutcome.COMMITTED
        assert len(reopened.records()) == 4
    finally:
        storage.close()


@pytest.mark.parametrize(
    "outcome,persist", [(CommitOutcome.FAILED, False), (CommitOutcome.UNKNOWN, False), (CommitOutcome.UNKNOWN, True)]
)
def test_acceptance_commit_failure_or_uncertainty_is_never_reported_as_saved(
    tmp_path: Path, outcome: CommitOutcome, persist: bool
) -> None:
    from contracts.errors import StorageUnavailable
    from tests.fakes.sqlite import CommitFaults

    scenario = Scenario()
    faults = CommitFaults()
    with faults.connection_patch():
        storage = SQLiteStorage.initialize(tmp_path, scenario.snapshot, Ledger(Decimal(10000)))
        try:
            source, request = acceptance_fixture()
            service = AcceptanceService(storage)
            faults.fail_next_commit(outcome, persist=persist)
            with pytest.raises(StorageUnavailable):
                service.record(source.records()[0], storage)
            assert not service.evaluate(request).allowed
        finally:
            storage.close()
