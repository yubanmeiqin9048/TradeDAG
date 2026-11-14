from pathlib import Path

from trading.config import load_settings


def test_deployment_configuration_uses_environment_then_file_then_defaults(
    tmp_path: Path,
) -> None:
    config_file = tmp_path / "local.toml"
    config_file.write_text(
        f'data_dir = "{tmp_path / "data"}"\n'
        'port = 8123\nsource_token = "file-secret"\n',
        encoding="utf-8",
    )
    settings = load_settings(
        config_file=config_file,
        environ={"TRADING_PORT": "8234", "TRADING_SOURCE_TOKEN": "env-secret"},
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
