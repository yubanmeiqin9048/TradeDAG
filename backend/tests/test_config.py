from pathlib import Path

import pytest
from trading.config import load_settings


def test_deployment_configuration_uses_environment_then_file_then_defaults(
    tmp_path: Path,
) -> None:
    config_file = tmp_path / "local.toml"
    config_file.write_text(
        'port = 8123\nsource_token = "file-secret"\n',
        encoding="utf-8",
    )
    settings = load_settings(
        config_file=config_file,
        environ={
            "TRADING_DATA_DIR": str(tmp_path / "data"),
            "TRADING_PORT": "8234",
            "TRADING_SOURCE_TOKEN": "env-secret",
        },
    )
    assert settings.port == 8234
    assert settings.host == "127.0.0.1"
    assert settings.data_dir == tmp_path / "data"
    assert settings.source_token.get_secret_value() == "env-secret"
    assert "secret" not in str(settings)


def test_invalid_configuration_reports_fields_without_echoing_secrets(
    tmp_path: Path,
) -> None:
    import pytest
    from trading.config import StartupError

    with pytest.raises(StartupError, match="host") as error:
        load_settings(
            environ={"TRADING_HOST": "0.0.0.0", "TRADING_SOURCE_TOKEN": "private-key"}
        )
    assert "private-key" not in str(error.value)
    config_file = tmp_path / "invalid.toml"
    config_file.write_text("auto_buy = true\n", encoding="utf-8")
    with pytest.raises(StartupError, match="auto_buy"):
        load_settings(config_file, environ={})


def test_data_directory_is_selected_before_local_configuration(tmp_path: Path) -> None:
    data = tmp_path / "chosen"
    data.mkdir()
    (data / "config.toml").write_text("port = 8123\n", encoding="utf-8")
    settings = load_settings(environ={"TRADING_DATA_DIR": str(data)})
    assert settings.port == 8123
    assert settings.config_file == data / "config.toml"
    (data / "config.toml").write_text('data_dir = "/tmp/redirect"\n', encoding="utf-8")
    import pytest
    from trading.config import StartupError

    with pytest.raises(StartupError, match="data_dir"):
        load_settings(environ={"TRADING_DATA_DIR": str(data)})


@pytest.mark.parametrize(
    ("platform", "environment_name", "directory_name"),
    [
        ("win32", "LOCALAPPDATA", "LightweightTrading"),
        ("linux", "XDG_DATA_HOME", "lightweight-trading"),
    ],
)
def test_default_data_directory_uses_platform_location(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    environment_name: str,
    directory_name: str,
) -> None:
    monkeypatch.setattr("trading.config.sys.platform", platform)
    settings = load_settings(environ={environment_name: str(tmp_path)})
    assert settings.data_dir == tmp_path / directory_name
    assert settings.config_file == tmp_path / directory_name / "config.toml"
