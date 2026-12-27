from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tradedag.kernel.errors import FormatError
from tradedag.platform.db import CONFIG_FORMAT, CONFIG_NAME, Settings, WorkbenchDatabase
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS


def test_initialize_creates_plugin_settings_and_persists_selections(tmp_path: Path) -> None:
    db = WorkbenchDatabase.initialize(tmp_path / "live", components=ALL_SCHEMA_COMPONENTS)
    raw = json.loads((db.directory / CONFIG_NAME).read_text(encoding="utf-8"))
    assert raw["format"] == CONFIG_FORMAT
    assert raw["plugins"] == {}
    assert raw["capabilities"] == {}
    assert "terminal" not in raw

    settings = Settings(db)
    assert settings.plugin_config("demo") == {}
    assert settings.single_selection("terminal") is None
    assert settings.multiple_selection("sources") == ()

    settings.save_plugin_config("demo", {"account_id": "10001", "retries": 2, "enabled": True})
    settings.set_single_selection("terminal", "demo")
    settings.set_multiple_selection("sources", ("alpha", "beta", "alpha"))

    reopened = Settings(WorkbenchDatabase.open(db.directory, components=ALL_SCHEMA_COMPONENTS))
    assert reopened.plugin_config("demo") == {"account_id": "10001", "retries": 2, "enabled": True}
    assert reopened.single_selection("terminal") == "demo"
    assert reopened.multiple_selection("sources") == ("alpha", "beta")

    reopened.set_single_selection("terminal", None)
    assert (
        Settings(WorkbenchDatabase.open(db.directory, components=ALL_SCHEMA_COMPONENTS)).single_selection("terminal")
        is None
    )


@pytest.mark.parametrize(
    "legacy_key,value",
    [
        ("connections", {"demo_source": {"endpoint": "https://example.invalid/", "secret": ""}}),
        ("terminal", {"plugin_id": "demo_terminal", "values": {}}),
    ],
)
def test_settings_rejects_legacy_top_level_keys(tmp_path: Path, legacy_key: str, value: dict[str, object]) -> None:
    db = WorkbenchDatabase.initialize(tmp_path / "live", components=ALL_SCHEMA_COMPONENTS)
    config_path = db.directory / CONFIG_NAME
    doc = json.loads(config_path.read_text(encoding="utf-8"))
    doc[legacy_key] = value
    config_path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(FormatError):
        Settings(db)


@pytest.mark.parametrize(
    "patch",
    [
        {"plugins": ["not-a-dict"]},
        {"capabilities": ["not-a-dict"]},
        {"capabilities": {"terminal": 123}},
        {"capabilities": {"sources": ["ok", ""]}},
    ],
)
def test_settings_rejects_corrupt_plugin_or_capability_documents(tmp_path: Path, patch: dict[str, object]) -> None:
    db = WorkbenchDatabase.initialize(tmp_path / "live", components=ALL_SCHEMA_COMPONENTS)
    config_path = db.directory / CONFIG_NAME
    doc = json.loads(config_path.read_text(encoding="utf-8"))
    doc.update(patch)
    config_path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(FormatError):
        Settings(db)


@pytest.mark.parametrize(
    "corrupt_entry",
    [
        "bad",
        ["not", "a", "dict"],
        {"path": []},
        {"bad": 1.5},
        {"nested": {"a": 1}},
        {"empty": None},
    ],
)
def test_settings_preserves_corrupt_single_plugin_entry_for_isolation_while_validating_writes(
    tmp_path: Path, corrupt_entry: object
) -> None:
    db = WorkbenchDatabase.initialize(tmp_path / "live", components=ALL_SCHEMA_COMPONENTS)
    config_path = db.directory / CONFIG_NAME
    doc = json.loads(config_path.read_text(encoding="utf-8"))
    doc["plugins"] = {"broken": corrupt_entry, "good": {"host": "https://ok.invalid"}}
    config_path.write_text(json.dumps(doc), encoding="utf-8")

    settings = Settings(db)
    assert settings.plugin_config("broken") == corrupt_entry
    assert settings.plugin_config("good") == {"host": "https://ok.invalid"}
    bad_values: Any = {"path": []}
    with pytest.raises(FormatError):
        settings.save_plugin_config("broken", bad_values)
