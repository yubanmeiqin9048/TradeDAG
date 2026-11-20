"""
账户费用规则通过管理 API 保存，以独立算例核对分舍入和固定规则引用。
"""

from decimal import Decimal
from pathlib import Path
from uuid import UUID

from core.unit_fees import calculate_fees
from storage.trading_units import TradingUnitRepository
from storage.workbench import WorkbenchStore
from tests.management.test_trading_units import client_for


def test_fee_settings_are_fixed_and_calculated_in_cents(tmp_path: Path) -> None:
    command = {
        "expected_revision": 0,
        "commission_rate": "0.0003",
        "minimum_commission": "5.00",
        "transfer_rate_sh": "0.00001",
        "transfer_rate_sz": "0.00001",
        "buy_tax_rate": "0",
        "sell_tax_rate": "0.0005",
    }
    with client_for(tmp_path) as client:
        assert client.get("/api/fee-rules").json() is None
        response = client.put("/api/fee-rules", json=command)
        assert response.status_code == 200
        saved = response.json()
        changed = client.put("/api/fee-rules", json={**command, "expected_revision": 1, "minimum_commission": "1.00"})
        assert changed.status_code == 200
        assert client.put("/api/fee-rules", json=command).status_code == 409
    store = WorkbenchStore.open(tmp_path)
    with store.transaction() as work:
        fixed = TradingUnitRepository(work.connection).fee_rule(UUID(saved["rule_id"]))
        assert fixed is not None
        assert calculate_fees(fixed, Decimal(1000), "SZ", "buy").total == Decimal("5.01")
        first = calculate_fees(fixed, Decimal(1000), "SZ", "sell").total
        cumulative = calculate_fees(fixed, Decimal(20000), "SZ", "sell").total
        assert first == Decimal("5.51")
        assert cumulative == Decimal("16.20")
        assert cumulative - first == Decimal("10.69")
        assert calculate_fees(fixed, Decimal(0), "SH", "sell").total == Decimal("0.00")
        assert calculate_fees(fixed, Decimal(1500), "SH", "buy").transfer_fee == Decimal("0.02")
    store.close()
    with client_for(tmp_path) as client:
        assert client.get("/api/fee-rules").json() == changed.json()
