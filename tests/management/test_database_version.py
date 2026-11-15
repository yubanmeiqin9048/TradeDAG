"""
DB10 元数据格式拒绝 DB9 及伪改版本，已有现场字节保持原样。
"""

import json
import sqlite3
from pathlib import Path

import pytest

from contracts.core import OperationRequest
from contracts.errors import StorageUnavailable
from storage.sqlite.repositories import SQLiteStorage
from tests.core.test_buying import buying_scenario


@pytest.mark.parametrize("old_payload", ["db9", "configuration", "task", "request"])
def test_db9_or_incomplete_public_metadata_is_rejected_without_modifying_files(
    tmp_path: Path, old_payload: str
) -> None:
    scenario, storage = buying_scenario(tmp_path)
    scenario.application().submit(OperationRequest("old", "pool-1"))
    storage.close()
    directory = tmp_path / "data"
    if old_payload == "db9":
        config = directory / "config.toml"
        config.write_text(
            config.read_text(encoding="utf-8").replace("database_version = 10", "database_version = 9"),
            encoding="utf-8",
        )
    with sqlite3.connect(directory / "trading.sqlite3") as connection:
        if old_payload == "db9":
            connection.execute("UPDATE database_identity SET database_version=9")
        elif old_payload == "configuration":
            payload = json.loads(connection.execute("SELECT payload FROM configurations").fetchone()[0])
            connection.execute("UPDATE configurations SET payload=?", (json.dumps(payload[:9]),))
        else:
            payload = json.loads(connection.execute("SELECT payload FROM tasks").fetchone()[0])
            if old_payload == "task":
                payload = payload[:15]
            else:
                payload[0] = payload[0][:6]
            connection.execute("UPDATE tasks SET payload=?", (json.dumps(payload),))
    before = {file.name: file.read_bytes() for file in directory.iterdir()}
    with pytest.raises(StorageUnavailable, match="重新初始化"):
        SQLiteStorage.open(directory)
    assert {file.name: file.read_bytes() for file in directory.iterdir()} == before
