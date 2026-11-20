"""
账户变化、竞争预览与真实 SQLite 提交故障均从 API 观察，不替换业务服务。
"""

import sqlite3
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.workbench import WorkbenchRuntime
from contracts.common import Deadline
from contracts.trading_units import AccountAssets
from contracts.workbench import ConnectionState, ExternalServices
from management.workbench import create_app
from terminal.workbench_account import WorkbenchAccountTerminal
from tests.fakes.scenario import ControlledClock
from tests.management.test_trading_units import client_for
from tests.modules.test_terminal import terminal_fixture


def new_unit(client: TestClient) -> str:
    response = client.post(
        "/api/trading-units",
        json={"request_id": str(uuid4()), "name": "归属", "max_holdings": 3, "allocation_mode": "batch_equal"},
    )
    assert response.status_code == 201
    return response.json()["unit_id"]


def assignment(identity: str, cash: str = "1000.00") -> dict[str, object]:
    return {
        "request_id": str(uuid4()),
        "unit_id": identity,
        "cash": cash,
        "lots": [
            {
                "market": "SZ",
                "code": "000001",
                "quantity": 100,
                "cost_amount": "1000.00",
                "acquired_on": "2026-11-13",
                "basis": "隔离历史记录",
            }
        ],
    }


def test_competing_previews_recheck_local_changes_and_do_not_borrow(tmp_path: Path) -> None:
    terminal, windows, clock = terminal_fixture()
    windows.pages["当日委托"] = windows.pages["当日委托"].splitlines()[0]
    with client_for(tmp_path, WorkbenchAccountTerminal(terminal, clock)) as client:
        left, right = new_unit(client), new_unit(client)
        command = assignment(left)
        first = client.post("/api/asset-assignments/preview", json=command).json()
        assert client.post("/api/asset-assignments/preview", json=command).json() == first
        assert client.post("/api/asset-assignments/preview", json={**command, "cash": "2000.00"}).status_code == 409
        second = client.post("/api/asset-assignments/preview", json=assignment(right)).json()
        assert client.post(f"/api/asset-assignments/{first['preview_id']}/confirm").status_code == 200
        assert client.post(f"/api/asset-assignments/{second['preview_id']}/confirm").status_code == 409
        assert client.get(f"/api/trading-units/{right}").json()["cash"] == "0.00"
        assert client.post("/api/asset-assignments/preview", json=assignment(right, "12000.00")).status_code == 409
        # 同单元同股第二次归属仍保留两个批次，不增加持股名额。
        again = client.post("/api/asset-assignments/preview", json=assignment(left)).json()
        assert client.post(f"/api/asset-assignments/{again['preview_id']}/confirm").status_code == 200
        ledger = client.get(f"/api/trading-units/{left}/ledger").json()
        assert ledger["occupied_slots"] == 1
        assert ledger["positions"][0]["quantity"] == 200
        assert len(ledger["positions"][0]["lots"]) == 2
        assert client.delete(f"/api/trading-units/{left}").status_code == 409
        assert client.post("/api/asset-assignments/preview", json=assignment(right)).status_code == 409
    assert windows.commands == []


@pytest.mark.parametrize("change", ["positions", "orders", "identity", "broken"])
def test_confirmation_rechecks_terminal_and_never_overwrites_ledger(tmp_path: Path, change: str) -> None:
    terminal, windows, clock = terminal_fixture()
    orders = windows.pages["当日委托"]
    windows.pages["当日委托"] = orders.splitlines()[0]
    with client_for(tmp_path, WorkbenchAccountTerminal(terminal, clock)) as client:
        identity = new_unit(client)
        preview = client.post("/api/asset-assignments/preview", json=assignment(identity)).json()
        if change == "positions":
            windows.pages["资金股票"] = windows.pages["资金股票"].replace("200\t100", "300\t200")
        elif change == "orders":
            windows.pages["当日委托"] = orders.replace("部撤\t100", "部成\t0")
        elif change == "identity":
            from dataclasses import replace

            windows.identity_value = replace(windows.identity_value, account_id="other-account")
        else:
            windows.pages["资金股票"] = "读取失败"
        response = client.post(f"/api/asset-assignments/{preview['preview_id']}/confirm")
        assert response.status_code == (409 if change in {"positions", "orders"} else 503)
        ledger = client.get(f"/api/trading-units/{identity}/ledger").json()
        assert ledger["unit"]["cash"] == "0.00"
        assert ledger["positions"] == []


@pytest.mark.parametrize("persist", [False, True])
def test_assignment_commit_failure_is_atomic_and_reopen_retry_is_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, persist: bool
) -> None:
    original_connect = sqlite3.connect
    fail = False

    class FaultConnection(sqlite3.Connection):
        def commit(self) -> None:
            nonlocal fail
            if fail:
                fail = False
                if persist:
                    super().commit()
                raise sqlite3.OperationalError("隔离驱动故障：提交失败或回执丢失")
            super().commit()

    def connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        return original_connect(*args, **kwargs, factory=FaultConnection)

    monkeypatch.setattr(sqlite3, "connect", connect)
    terminal, windows, clock = terminal_fixture()
    windows.pages["当日委托"] = windows.pages["当日委托"].splitlines()[0]
    with client_for(tmp_path, WorkbenchAccountTerminal(terminal, clock)) as client:
        identity = new_unit(client)
        preview = client.post("/api/asset-assignments/preview", json=assignment(identity)).json()
        url = f"/api/asset-assignments/{preview['preview_id']}/confirm"
        fail = True
        assert client.post(url).status_code == 503
    terminal, windows, clock = terminal_fixture()
    windows.pages["当日委托"] = windows.pages["当日委托"].splitlines()[0]
    with client_for(tmp_path, WorkbenchAccountTerminal(terminal, clock)) as client:
        before = client.get(f"/api/trading-units/{identity}/ledger").json()
        assert before["unit"]["cash"] == ("1000.00" if persist else "0.00")
        assert len(before["positions"]) == int(persist)
        assert client.post(url).status_code == 200
        assert client.post(url).status_code == 200
        after = client.get(f"/api/trading-units/{identity}/ledger").json()
        assert after["unit"]["cash"] == "1000.00"
        assert after["positions"][0]["quantity"] == 100
        assert len(after["positions"][0]["lots"]) == 1


def test_empty_local_database_does_not_imply_an_empty_account(tmp_path: Path) -> None:
    with client_for(tmp_path) as client:
        assert client.get("/api/account-assets").status_code == 503
        identity = new_unit(client)
        assert client.post("/api/asset-assignments/preview", json=assignment(identity)).status_code == 503


@pytest.mark.parametrize("age,expected", [(5, 200), (6, 503)])
def test_account_age_is_measured_from_start_not_just_completion(tmp_path: Path, age: int, expected: int) -> None:
    clock = ControlledClock()

    class SnapshotTerminal:
        def status(self) -> ConnectionState:
            return ConnectionState.AVAILABLE

        def close(self, deadline: Deadline) -> bool:
            return True

        def query_account(self, deadline: Deadline) -> AccountAssets:
            return AccountAssets(
                account_id="isolated",
                trading_date=clock.now().date(),
                started_at=clock.now() - timedelta(seconds=age),
                completed_at=clock.now() - timedelta(seconds=3),
                available_cash="1.00",
                positions=(),
                unsettled_orders=False,
            )

    runtime = WorkbenchRuntime(tmp_path, clock=clock, services=ExternalServices(terminal=SnapshotTerminal()))
    with TestClient(create_app(runtime), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as client:
        assert client.get("/api/account-assets").status_code == expected
