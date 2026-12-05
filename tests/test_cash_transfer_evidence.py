"""
验证资金流水公开模型保留日期精度，并兼容既有时刻精度的持久化证据。
"""

from datetime import date, datetime
from decimal import Decimal

import pytest
from pydantic import TypeAdapter

from app.terminal_api.plugin import CashTransferEvidence


@pytest.mark.parametrize(
    ("occurred_at", "encoded"),
    [
        (date(2026, 11, 20), "2026-11-20"),
        (datetime.fromisoformat("2026-11-20T00:00:00+08:00"), "2026-11-20T00:00:00+08:00"),
        (datetime.fromisoformat("2026-11-20T10:15:30+08:00"), "2026-11-20T10:15:30+08:00"),
        (datetime.fromisoformat("2026-11-19T18:15:30+00:00"), "2026-11-19T18:15:30Z"),
    ],
)
def test_cash_transfer_round_trip_preserves_date_or_timestamp_precision(
    occurred_at: datetime | date, encoded: str
) -> None:
    evidence = CashTransferEvidence("test", "bank-001", occurred_at, Decimal("2000.00"))
    adapter = TypeAdapter(CashTransferEvidence)
    payload = adapter.dump_json(evidence)
    assert adapter.dump_python(evidence, mode="json")["occurred_at"] == encoded
    restored = adapter.validate_json(payload)
    assert restored == evidence
    assert type(restored.occurred_at) is type(occurred_at)


def test_cash_transfer_reads_existing_timestamp_evidence() -> None:
    restored = TypeAdapter(CashTransferEvidence).validate_json(
        '{"account_id":"test","transfer_id":"bank-old","occurred_at":"2026-11-20T09:30:00+08:00","amount":"2000"}'
    )
    assert isinstance(restored.occurred_at, datetime)
    assert restored.occurred_at == datetime.fromisoformat("2026-11-20T09:30:00+08:00")
    assert restored.amount == Decimal(2000)
