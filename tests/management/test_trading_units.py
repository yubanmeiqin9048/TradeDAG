"""
交易单元管理 API 使用新业务和隔离 SQLite，终端仅在外部合同处替换。
"""

from pathlib import Path
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from app.workbench import WorkbenchRuntime
from contracts.trading_units import UnitReservation
from contracts.workbench import ExternalServices
from management.workbench import create_app
from storage.trading_units import TradingUnitRepository
from storage.workbench import WorkbenchStore
from terminal.workbench_account import WorkbenchAccountTerminal
from tests.modules.test_terminal import terminal_fixture


def client_for(directory: Path, terminal: WorkbenchAccountTerminal | None = None) -> TestClient:
    return TestClient(
        create_app(
            WorkbenchRuntime(
                directory, services=ExternalServices(terminal=terminal), clock=terminal.clock if terminal else None
            )
        ),
        base_url="http://127.0.0.1:8765",
        client=("127.0.0.1", 50000),
        headers={"origin": "http://127.0.0.1:8765"},
    )


def test_unit_configuration_is_independent_and_survives_reopening(tmp_path: Path) -> None:
    command = {"request_id": str(uuid4()), "name": "长期", "max_holdings": 3, "allocation_mode": "remaining_slots"}
    with client_for(tmp_path) as client:
        response = client.post("/api/trading-units", json=command)
        assert response.status_code == 201
        unit = response.json()
        assert unit["cash"] == "0.00"
        assert client.post("/api/trading-units", json=command).json() == unit
        url = f"/api/trading-units/{unit['unit_id']}"
        changed = client.patch(
            url, json={"expected_revision": 1, "name": "短期", "max_holdings": 5, "allocation_mode": "batch_equal"}
        )
        assert changed.status_code == 200
        assert changed.json()["revision"] == 2
        assert client.patch(url, json={"expected_revision": 1, "name": "过期"}).status_code == 409
    with client_for(tmp_path) as client:
        assert client.get(url).json() == changed.json()
        assert client.get("/api/trading-units").json()["total"] == 1
        assert client.post("/api/trading-units", json=command).json() == unit


def test_terminal_snapshot_and_two_units_same_security_keep_batches(tmp_path: Path) -> None:
    terminal, windows, clock = terminal_fixture()
    # 隔离终端的完整空委托表证明当前没有未决委托，不发送任何命令。
    windows.pages["当日委托"] = windows.pages["当日委托"].splitlines()[0]
    with client_for(tmp_path, WorkbenchAccountTerminal(terminal, clock)) as client:
        account = client.get("/api/account-assets")
        assert account.status_code == 200
        assert account.json()["unallocated_cash"] == "12345.67"
        assert account.json()["unallocated_positions"][0]["quantity"] == 200
        ids = []
        for name, cash, cost, day in [
            ("甲", "1000.00", "900.00", "2026-11-12"),
            ("乙", "2000.00", "1100.00", "2026-11-13"),
        ]:
            unit = client.post(
                "/api/trading-units",
                json={"request_id": str(uuid4()), "name": name, "max_holdings": 3, "allocation_mode": "batch_equal"},
            ).json()
            ids.append(unit["unit_id"])
            preview = client.post(
                "/api/asset-assignments/preview",
                json={
                    "request_id": str(uuid4()),
                    "unit_id": unit["unit_id"],
                    "cash": cash,
                    "lots": [
                        {
                            "market": "SZ",
                            "code": "000001",
                            "quantity": 100,
                            "acquired_on": day,
                            "cost_amount": cost,
                            "basis": "历史成交记录含买费",
                        }
                    ],
                },
            )
            assert preview.status_code == 201
            confirmed = client.post(f"/api/asset-assignments/{preview.json()['preview_id']}/confirm")
            assert confirmed.status_code == 200
            assert (
                client.post(f"/api/asset-assignments/{preview.json()['preview_id']}/confirm").json() == confirmed.json()
            )
        positions = [client.get(f"/api/trading-units/{identity}/ledger").json() for identity in ids]
        assert [item["positions"][0]["cost_price"] for item in positions] == ["9.00", "11.00"]
        assert positions[0]["positions"][0]["position_id"] != positions[1]["positions"][0]["position_id"]
        assert positions[0]["positions"][0]["lots"][0]["acquired_on"] == "2026-11-12"
        assert client.get("/api/account-assets").json()["unallocated_cash"] == "9345.67"
        assert client.get("/api/account-assets").json()["unallocated_positions"] == []
    assert windows.commands == []
    with client_for(tmp_path) as client:
        assert client.get(f"/api/trading-units/{ids[0]}/ledger").json() == positions[0]


def test_reservations_references_and_archive_preserve_resources(tmp_path: Path) -> None:
    with client_for(tmp_path) as client:
        identity = client.post(
            "/api/trading-units",
            json={
                "request_id": str(uuid4()),
                "name": "原单归属",
                "max_holdings": 2,
                "allocation_mode": "remaining_slots",
            },
        ).json()["unit_id"]
    store = WorkbenchStore.open(tmp_path)
    with store.transaction() as work:
        repo = TradingUnitRepository(work.connection)
        for _ in range(2):
            repo.save_reservation(
                UnitReservation(
                    order_id=uuid4(),
                    unit_id=UUID(identity),
                    market="SH",
                    code="600000",
                    side="buy",
                    cash="500.00",
                    quantity=100,
                )
            )
        repo.replace_references(uuid4(), [UUID(identity)])
        work.commit()
    store.close()
    with client_for(tmp_path) as client:
        url = f"/api/trading-units/{identity}"
        ledger = client.get(f"{url}/ledger").json()
        assert ledger["occupied_slots"] == 1
        assert ledger["reserved_cash"] == "1000.00"
        assert len(ledger["reservations"]) == 2
        assert client.delete(url).status_code == 409
        assert client.patch(url, json={"expected_revision": 1, "archived": True}).json()["archived"] is True
        assert set(client.get(f"{url}/ledger").json()["pending_items"]) == {"存在未决原单预占", "存在有效工作流引用"}
