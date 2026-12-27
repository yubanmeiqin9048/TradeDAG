from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from tests.support.scenes import Scene, source, trade
from tests.support.terminal_fake import fill_fact, order_fact, position_fact
from tradedag.kernel.errors import FormatError
from tradedag.platform.db import CONFIG_NAME, DATABASE_NAME, SCHEMA_VERSION, WorkbenchDatabase
from tradedag.runtime import open_workbench
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.sources._sql import SourceStore
from tradedag.trading.account._sql import AccountStore


def _snapshot_files(directory: Path) -> dict[str, bytes]:
    return {
        path.relative_to(directory).as_posix(): path.read_bytes()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


def _mutate_old_schema_version(directory: Path) -> None:
    with sqlite3.connect(directory / DATABASE_NAME) as conn:
        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION - 1}")


def _mutate_wrong_config_format(directory: Path) -> None:
    path = directory / CONFIG_NAME
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["format"] = "trading.workbench.config/2"
    path.write_text(json.dumps(payload), encoding="utf-8")


def _mutate_store_id_mismatch(directory: Path) -> None:
    path = directory / CONFIG_NAME
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["store_id"] = str(uuid4())
    path.write_text(json.dumps(payload), encoding="utf-8")


def _mutate_wrong_application_id(directory: Path) -> None:
    with sqlite3.connect(directory / DATABASE_NAME) as conn:
        conn.execute("PRAGMA application_id=12345")


def _mutate_corrupted_sqlite_bytes(directory: Path) -> None:
    (directory / DATABASE_NAME).write_bytes(b"not a valid sqlite3 database file \x00\xff")


def _mutate_corrupted_unused_table_page(directory: Path) -> None:
    path = directory / DATABASE_NAME
    with closing(sqlite3.connect(path)) as conn:
        (page_size,) = conn.execute("PRAGMA page_size").fetchone()
        (root_page,) = conn.execute("SELECT rootpage FROM sqlite_schema WHERE name='source_publications'").fetchone()
    assert root_page > 1
    with path.open("r+b") as file:
        file.seek((root_page - 1) * page_size)
        file.write(b"\x00")


def _mutate_missing_config(directory: Path) -> None:
    (directory / CONFIG_NAME).unlink()


def _mutate_missing_database(directory: Path) -> None:
    (directory / DATABASE_NAME).unlink()


def _mutate_tampered_table_definition(directory: Path) -> None:
    with sqlite3.connect(directory / DATABASE_NAME) as conn:
        conn.execute("DROP TABLE source_publications")
        conn.execute("CREATE TABLE source_publications(id TEXT PRIMARY KEY, data TEXT)")


def _mutate_tampered_index_definition(directory: Path) -> None:
    with sqlite3.connect(directory / DATABASE_NAME) as conn:
        conn.execute("DROP INDEX ex_one_order")
        conn.execute("CREATE INDEX ex_one_order ON ex_order(id)")


def _mutate_tampered_trigger_definition(directory: Path) -> None:
    with sqlite3.connect(directory / DATABASE_NAME) as conn:
        conn.execute("DROP TRIGGER wb_posting_account_revision")
        conn.execute("CREATE TRIGGER wb_posting_account_revision AFTER INSERT ON wb_posting BEGIN SELECT 1; END")


def _mutate_missing_account_revision_seed(directory: Path) -> None:
    with sqlite3.connect(directory / DATABASE_NAME) as conn:
        conn.execute("DELETE FROM wb_account_revision")


def _mutate_missing_change_topic_seed(directory: Path) -> None:
    with sqlite3.connect(directory / DATABASE_NAME) as conn:
        conn.execute("DELETE FROM wb_change_revision WHERE topic='orders'")


@pytest.mark.parametrize(
    ("case_name", "mutator"),
    [
        ("old_schema_version", _mutate_old_schema_version),
        ("wrong_config_format", _mutate_wrong_config_format),
        ("store_id_mismatch", _mutate_store_id_mismatch),
        ("wrong_application_id", _mutate_wrong_application_id),
        ("corrupted_sqlite_bytes", _mutate_corrupted_sqlite_bytes),
        ("corrupted_unused_table_page", _mutate_corrupted_unused_table_page),
        ("missing_config", _mutate_missing_config),
        ("missing_database", _mutate_missing_database),
        ("tampered_table_definition", _mutate_tampered_table_definition),
        ("tampered_index_definition", _mutate_tampered_index_definition),
        ("tampered_trigger_definition", _mutate_tampered_trigger_definition),
        ("missing_account_revision_seed", _mutate_missing_account_revision_seed),
        ("missing_change_topic_seed", _mutate_missing_change_topic_seed),
    ],
)
def test_incompatible_tampered_mismatched_or_corrupted_directory_is_rejected_without_fallback(
    tmp_path: Path, case_name: str, mutator: Callable[[Path], None]
) -> None:
    case_dir = tmp_path / case_name
    WorkbenchDatabase.initialize(case_dir, components=ALL_SCHEMA_COMPONENTS)
    mutator(case_dir)
    before = _snapshot_files(case_dir)

    with pytest.raises(FormatError):
        WorkbenchDatabase.open(case_dir, components=ALL_SCHEMA_COMPONENTS)
    assert _snapshot_files(case_dir) == before

    with pytest.raises(FormatError), open_workbench(case_dir, port=9001, plugins=(), synchronous="OFF"):
        pass
    assert _snapshot_files(case_dir) == before


def _capture_disk_account_and_source_state(directory: Path) -> dict[str, object]:
    db = WorkbenchDatabase.open(directory, components=ALL_SCHEMA_COMPONENTS)
    account_store = AccountStore()
    with db.read() as tx:
        return {
            "store_id": str(db.store_id),
            "account": account_store.latest_account(tx),
            "baseline": account_store.get_baseline(tx),
            "coverage": account_store.get_coverage(tx),
            "reconciliation": account_store.latest_reconciliation(tx),
            "blockers": account_store.list_blockers(tx),
            "publications": SourceStore().list_publications(tx),
        }


def _capture_workbench_state(scene: Scene, directory: Path, *, formula_id: str, order_id: str) -> dict[str, object]:
    db = WorkbenchDatabase.open(directory, components=ALL_SCHEMA_COMPONENTS)
    reconciliation = scene.call("GET", "account/reconciliation")
    return {
        "store_id": str(db.store_id),
        "formula": scene.call("GET", f"formulas/{formula_id}"),
        "presets": scene.call("GET", f"formulas/{formula_id}/presets")["items"],
        "workflows": [
            (w["workflow_id"], w["name"], w["revision_id"], w["paused"], w["archived"])
            for w in scene.call("GET", "workflows")["items"]
        ],
        "runs": scene.call("GET", "runs")["items"],
        "units": scene.call("GET", "units")["items"],
        "positions": scene.call("GET", "positions")["items"],
        "lots": scene.call("GET", "lots")["items"],
        "reservations": scene.call("GET", "reservations")["items"],
        "fee_rule": scene.call("GET", "account/fee-rule"),
        "external_trades": scene.call("GET", "account/external-trades")["items"],
        "account": scene.call("GET", "account"),
        "reconciliation_summary": (
            reconciliation["complete"],
            reconciliation["covered_through"],
            reconciliation["checks"],
        ),
        "resources": scene.call("GET", "account/resources"),
        "unassigned": scene.call("GET", "account/unassigned"),
        "batches": scene.call("GET", "batches")["items"],
        "plans": scene.call("GET", "plans")["items"],
        "orders": scene.call("GET", "orders")["items"],
        "fills": scene.call("GET", f"orders/{order_id}/fills")["items"],
        "evidence": scene.call("GET", f"orders/{order_id}/evidence")["items"],
    }


def test_full_domain_persistence_lifecycle_empty_init_reopen_backup_and_restore(tmp_path: Path) -> None:
    bootstrap_dir = tmp_path / "bootstrap"
    scene = Scene(bootstrap_dir)
    live_dir = tmp_path / "live"
    live_dir.mkdir()
    assert not any(live_dir.iterdir())

    day = scene.clock.now().date()
    day_str = day.strftime("%Y%m%d")
    scene.window.holdings = (position_fact("600001", "SH", 300, 300),)

    with scene.open(live_dir) as s:
        assert s.call("GET", "units")["total"] == 0
        assert s.call("GET", "workflows")["total"] == 0
        s.call(
            "PUT",
            "plugins/niulai/config",
            {"values": {"endpoint": "https://www.gushi.in/quant_api/v1/", "token": "offline"}},
        )
        s.call("PUT", "plugins/capabilities/sources", {"plugin_ids": ["niulai"]})
        s.call(
            "PUT",
            "plugins/xiadan/config",
            {"values": {"path": str(tmp_path / "xiadan.exe"), "account_id": "test"}},
        )
        s.call("PUT", "plugins/capabilities/terminal", {"plugin_id": "xiadan"})
        s.call("PUT", "plugins/offline_market/config", {"values": {}})
        s.call("PUT", "plugins/capabilities/market", {"plugin_id": "offline_market"})

    with scene.open(live_dir) as s:
        s.call(
            "PUT",
            "formulas/life_factor",
            {
                "formula_id": "life_factor",
                "name": "生命周期因子",
                "text": "CLOSE > N",
                "parameters": [{"name": "N", "kind": "number", "default": 5.0, "minimum": 0.0, "maximum": 100.0}],
                "outputs": [],
                "archived": False,
            },
        )
        s.call(
            "PUT",
            "formulas/life_factor/presets/default_preset",
            {
                "preset_id": "default_preset",
                "formula_id": "life_factor",
                "name": "默认预设",
                "parameters": {"N": 8.0},
            },
        )

        unit_id = s.setup_unit(
            "持久化单元",
            "20000",
            lots=[
                {
                    "security": {"market": "SH", "code": "600001"},
                    "shares": 200,
                    "amount": "2000",
                    "fee": "5",
                    "bought": (day - timedelta(days=1)).isoformat(),
                }
            ],
        )

        s.clock.at += timedelta(seconds=10)
        s.window.fills += (
            replace(
                fill_fact(
                    "600001",
                    "SH",
                    "买入",
                    "manual-9001",
                    day_str,
                    filled_day=day_str,
                    identity="ext-fill-1",
                    quantity="100",
                    amount="1000",
                ),
                occurred_at=s.clock.now(),
            ),
        )
        s.window.holdings = (position_fact("600001", "SH", 400, 300),)
        s.window.available_cash = Decimal(58995)
        reconciled = s.call("POST", "account/refresh")
        assert reconciled["complete"] is True
        assert len(s.call("GET", "account/external-trades")["items"]) == 1

        workflow_id, revision_id = s.graph(
            {
                "src": source("half_past_ten"),
                "trade": trade(unit_id, 1),
            },
            [("src", "trade")],
        )
        run_id = s.run(workflow_id, revision_id)
        assert s.call("GET", f"runs/{run_id}")["status"] == "succeeded"
        plans = s.call("GET", "plans")["items"]
        assert len(plans) == 1
        plan = plans[0]

        order = s.call("POST", f"plans/{plan['plan_id']}/confirm")
        order_id = order["order_id"]
        contract = order["external_order_id"]
        assert contract is not None

        s.window.orders += (
            order_fact(
                "000002",
                "SZ",
                "买入",
                contract,
                day_str,
                quantity=plan["shares"],
                filled=100,
                price=plan["limit_price"],
                status="已报",
                cancelled=0,
                amount="1000",
            ),
        )
        s.window.fills += (
            fill_fact(
                "000002",
                "SZ",
                "买入",
                contract,
                day_str,
                filled_day=day_str,
                identity="ord-fill-1",
                quantity="100",
                amount="1000",
            ),
        )
        queried = s.call("POST", f"orders/{order_id}/query")
        assert queried["filled_shares"] == 100
        assert queried["reconciliation"] == "tracking"

        s.clock.at += timedelta(seconds=10)
        s.window.holdings = (
            position_fact("600001", "SH", 400, 300),
            position_fact("000002", "SZ", 100, 0),
            position_fact("600002", "SH", 100, 100),
        )
        blocked_refresh = s.call("POST", "account/refresh")
        assert blocked_refresh["complete"] is False

        live_state = _capture_workbench_state(s, live_dir, formula_id="life_factor", order_id=order_id)
        assert live_state["presets"]
        assert live_state["external_trades"]
        assert live_state["fills"]
        assert live_state["evidence"]
        assert live_state["reservations"]

        backup = s.call("POST", "backups")
        backup_id = backup["backup_id"]
        verified = s.call("POST", f"backups/{backup_id}/verify")
        assert verified["backup_id"] == backup_id
        assert verified["store_id"] == live_state["store_id"]

        restored_dir = tmp_path / "restored"
        restored = s.call("POST", f"backups/{backup_id}/restore", {"directory": str(restored_dir)})
        assert restored["backup_id"] == backup_id
        assert restored["store_id"] == live_state["store_id"]

    live_disk_state = _capture_disk_account_and_source_state(live_dir)
    assert live_disk_state["baseline"] is not None
    assert live_disk_state["reconciliation"] is not None
    assert live_disk_state["publications"]
    assert live_disk_state["blockers"]

    restored_disk_state = _capture_disk_account_and_source_state(restored_dir)
    assert restored_disk_state == live_disk_state

    with scene.open(live_dir) as reopened:
        reopened_state = _capture_workbench_state(reopened, live_dir, formula_id="life_factor", order_id=order_id)
        assert reopened_state == live_state

    backup_folder = live_dir / "backups" / backup_id
    backup_files_before = _snapshot_files(backup_folder)

    with scene.open(restored_dir) as restored_scene:
        restored_state = _capture_workbench_state(
            restored_scene, restored_dir, formula_id="life_factor", order_id=order_id
        )
        assert restored_state == live_state
    assert _snapshot_files(backup_folder) == backup_files_before
