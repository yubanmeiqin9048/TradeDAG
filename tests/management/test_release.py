"""
发行 CLI 的资源定位合同；源码与安装入口共用 Web 包锚点。
"""

import sys
from importlib.resources import files
from pathlib import Path

import pytest

from app.config import load_configuration
from cli import default_data_directory, main, static_directory


def test_cli_static_resources_always_use_the_web_package() -> None:
    assert static_directory() == Path(str(files("web").joinpath("static")))


def test_directory_selection_precedes_configuration_and_cannot_redirect_the_site(tmp_path: Path) -> None:
    selected = tmp_path / "selected with spaces"
    other = tmp_path / "other"
    assert main(["init", "--data-dir", str(selected)]) == 0
    assert main(["init", "--data-dir", str(other)]) == 0
    configuration = selected / "config.toml"
    before = (selected / "trading.sqlite3").read_bytes()
    assert main(["backup", "--config", str(configuration)]) == 0
    assert main(["backup", "--data-dir", str(selected), "--config", str(other / "config.toml")]) == 1
    assert (selected / "trading.sqlite3").read_bytes() == before
    configuration.write_text(
        configuration.read_text(encoding="utf-8").replace("[program]", f'[program]\ndata_dir = "{other.as_posix()}"'),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="program"):
        load_configuration(selected, environment={})
    assert (selected / "trading.sqlite3").read_bytes() == before


def test_platform_default_directory_uses_the_platform_location(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    variable, suffix = (
        ("LOCALAPPDATA", "LightweightTrading") if sys.platform == "win32" else ("XDG_DATA_HOME", "lightweight-trading")
    )
    monkeypatch.setenv(variable, str(tmp_path))
    assert default_data_directory() == tmp_path / suffix
