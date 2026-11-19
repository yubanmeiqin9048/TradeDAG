"""
本机配置设置的文件与 HTTP 契约；秘密只写不读，保存后重启生效。
"""

import json
from pathlib import Path
from typing import Any, cast

from fastapi.testclient import TestClient

from app.config import load_configuration
from app.local_settings import LocalSettingsStore
from contracts.management import LocalSettingsUpdate
from tests.core.test_buying import buying_scenario
from tests.fakes.maintenance import prepare_data

ORIGIN = {"origin": "http://127.0.0.1:8765"}
TEST_KEY = "abc123"
TEST_ACCOUNT = "demo-account"


def test_local_settings_preserve_other_config_and_clear_optional_values(tmp_path: Path) -> None:
    prepare_data(tmp_path)
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        config_path.read_text(encoding="utf-8").replace("[pools]", "# 选股来源\n[pools]"),
        encoding="utf-8",
    )
    store = LocalSettingsStore(tmp_path)
    factors_dir = tmp_path / "factors"
    terminal = tmp_path / "xiadan.exe"

    initial = cast(dict[str, Any], store.status())
    assert initial["available"] is True
    assert initial["source"] == {"configured": False, "timeout_seconds": 5}
    assert initial["market"] == {"host": None, "port": None}
    assert initial["terminal"]["configured"] is False
    assert initial["factors"]["directory"] is None
    assert initial["program"]["mode"] == "production"

    saved = cast(
        dict[str, Any],
        store.save(
            LocalSettingsUpdate(
                api_key=TEST_KEY,
                source_timeout_seconds=9,
                market_host="127.0.0.1",
                market_port=7709,
                terminal_configured=True,
                terminal_account_id=TEST_ACCOUNT,
                terminal_path=str(terminal),
                terminal_timeout_seconds=6,
                factors_directory=str(factors_dir),
                program_mode="simulation",
                operation_timeout_seconds=7,
                port=8777,
            )
        ),
    )
    assert saved["source"] == {"configured": True, "timeout_seconds": 9}
    assert saved["market"] == {"host": "127.0.0.1", "port": 7709}
    assert saved["terminal"]["configured"] is True
    assert saved["terminal"]["account_configured"] is True
    assert saved["terminal"]["path"] == str(terminal)
    assert saved["factors"]["directory"] == str(factors_dir)
    assert saved["program"]["mode"] == "simulation"
    assert saved["program"]["operation_timeout_seconds"] == 7
    assert saved["program"]["port"] == 8777
    assert TEST_KEY not in json.dumps(saved, ensure_ascii=False)
    assert TEST_ACCOUNT not in json.dumps(saved, ensure_ascii=False)
    assert "# 选股来源" in config_path.read_text(encoding="utf-8")

    config = load_configuration(tmp_path)
    assert config.source.token == TEST_KEY
    assert config.terminal.account_id == TEST_ACCOUNT
    assert config.market.host == "127.0.0.1" and config.market.port == 7709

    cleared = cast(
        dict[str, Any],
        store.save(
            LocalSettingsUpdate(
                api_key="",
                source_timeout_seconds=15,
                market_host="",
                market_port=None,
                terminal_configured=False,
                terminal_account_id=None,
                terminal_path="",
                terminal_timeout_seconds=5,
                factors_directory="",
                program_mode="production",
                operation_timeout_seconds=5,
                port=8765,
            )
        ),
    )
    assert cleared["source"]["configured"] is False
    assert cleared["market"] == {"host": None, "port": None}
    assert cleared["terminal"]["configured"] is False
    assert cleared["factors"]["directory"] is None
    text = config_path.read_text(encoding="utf-8")
    assert "account_id" not in text and "directory" not in text


def test_local_settings_api_never_echoes_secrets(tmp_path: Path) -> None:
    from management.api import create_app

    prepare_data(tmp_path)
    scenario, storage = buying_scenario(tmp_path)
    client = TestClient(
        create_app(scenario.application(), local_settings=LocalSettingsStore(tmp_path)),
        base_url="http://127.0.0.1:8765",
        client=("127.0.0.1", 1234),
    )
    factors_dir = tmp_path / "factors"
    terminal = tmp_path / "xiadan.exe"
    payload = {
        "source": {"api_key": TEST_KEY, "timeout_seconds": 9},
        "market": {"host": "127.0.0.1", "port": 7709},
        "terminal": {
            "configured": True,
            "account_id": TEST_ACCOUNT,
            "path": str(terminal),
            "timeout_seconds": 6,
        },
        "factors": {"directory": str(factors_dir)},
        "program": {"mode": "simulation", "operation_timeout_seconds": 7, "port": 8777},
    }

    initial = client.get("/api/settings/local")
    assert initial.status_code == 200
    assert initial.json()["source"]["configured"] is False

    saved = client.put("/api/settings/local", json=payload, headers=ORIGIN)
    assert saved.status_code == 200
    assert saved.json()["source"]["configured"] is True
    assert saved.json()["terminal"]["account_configured"] is True
    assert saved.json()["restart_required"] is True
    assert TEST_KEY not in saved.text and TEST_ACCOUNT not in saved.text
    assert load_configuration(tmp_path).source.token == TEST_KEY

    cleared = client.put(
        "/api/settings/local",
        json={
            **payload,
            "source": {"api_key": "", "timeout_seconds": 15},
            "terminal": {"configured": False, "account_id": None, "path": "", "timeout_seconds": 6},
        },
        headers=ORIGIN,
    )
    assert cleared.status_code == 200
    assert cleared.json()["source"]["configured"] is False
    assert cleared.json()["terminal"]["configured"] is False
    storage.close()
