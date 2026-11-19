"""
本机分段配置的公开加载边界；非法输入不能暴露秘密或选择旧实现。
"""

from pathlib import Path

import pytest

from app.config import load_configuration
from contracts.errors import ContractViolation
from contracts.lifecycle import ExecutionMode


def configuration_text() -> str:
    return f"""
[program]
mode = "simulation"
operation_timeout_seconds = 5
[storage]
implementation = "sqlite"
[pools]
implementation = "gushi"
token = "isolated-secret"
timeout_seconds = 5
[factors]
implementation = "builtin_local"
[market]
implementation = "eltdx_baostock"
host = "127.0.0.1"
port = 7709
[market_rules]
implementation = "ordinary_a"
[portfolio]
implementation = "ledger"
[execution_rules]
implementation = "ordinary_a"
[terminal]
implementation = "xiadan"
account_id = "isolated-account"
path = "{(Path.cwd() / "isolated" / "xiadan.exe").as_posix()}"
timeout_seconds = 5
"""


def test_segmented_configuration_keeps_secrets_out_of_public_state(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(configuration_text(), encoding="utf-8")
    config = load_configuration(tmp_path, environment={})
    assert config.mode == ExecutionMode.SIMULATION
    assert config.directory == tmp_path.resolve()
    assert "isolated-secret" not in repr(config)
    assert "isolated-secret" not in repr(config.view())


def test_legacy_acceptance_section_is_ignored_without_reopening_it(tmp_path: Path) -> None:
    (tmp_path / "config.toml").write_text(
        configuration_text() + '\n[acceptance]\nimplementation = "records"\n', encoding="utf-8"
    )
    config = load_configuration(tmp_path, environment={})
    implementations = config.view()["implementations"]
    assert isinstance(implementations, dict)
    assert "acceptance" not in implementations


@pytest.mark.parametrize(
    "extra",
    ['\nsecret_alias = "isolated-secret"', '\n[unknown]\nvalue = "isolated-secret"'],
)
def test_unknown_configuration_never_echoes_values(tmp_path: Path, extra: str) -> None:
    (tmp_path / "config.toml").write_text(configuration_text() + extra, encoding="utf-8")
    with pytest.raises(ContractViolation) as failure:
        load_configuration(tmp_path, environment={})
    assert "isolated-secret" not in str(failure.value)


def test_legacy_environment_alias_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "config.toml").write_text(configuration_text(), encoding="utf-8")
    with pytest.raises(ContractViolation, match="旧") as failure:
        load_configuration(tmp_path, environment={"TRADING_TOKEN": "isolated-secret"})
    assert "isolated-secret" not in str(failure.value)


def test_market_defaults_to_sdk_servers_and_preserves_explicit_server(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(configuration_text(), encoding="utf-8")
    explicit = load_configuration(tmp_path, environment={})
    assert (explicit.market.host, explicit.market.port) == ("127.0.0.1", 7709)
    path.write_text(configuration_text().replace('host = "127.0.0.1"\nport = 7709\n', ""), encoding="utf-8")
    defaults = load_configuration(tmp_path, environment={})
    assert defaults.market.host is None and defaults.market.port is None


@pytest.mark.parametrize("missing", ['host = "127.0.0.1"\n', "port = 7709\n"])
def test_market_rejects_incomplete_server_override(tmp_path: Path, missing: str) -> None:
    (tmp_path / "config.toml").write_text(configuration_text().replace(missing, ""), encoding="utf-8")
    with pytest.raises(ContractViolation):
        load_configuration(tmp_path, environment={})
