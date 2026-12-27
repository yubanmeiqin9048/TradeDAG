from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from tradedag_sdk import (
    FRAMEWORK_VERSION,
    PLUGIN_MANIFEST_NAME,
    PluginContext,
    SystemClock,
    check_plugin,
    load_plugin,
    normalize_config,
)
from tradedag_sdk.__main__ import main as cli_main
from tradedag_sdk.market import MARKET_API_VERSION, MarketCapability
from tradedag_sdk.sources import SOURCES_API_VERSION, SourcesCapability
from tradedag_sdk.terminal import TERMINAL_API_VERSION, TerminalCapability


def _write_plugin(
    root: Path,
    directory_name: str,
    source: str,
    *,
    plugin_id: str | None = None,
    name: str = "综合示例插件",
    version: str = "1.2.3",
    framework_version: int | str = FRAMEWORK_VERSION,
    requires_python: str = ">=3.14",
    capabilities: str = f"terminal = {TERMINAL_API_VERSION}\nsources = {SOURCES_API_VERSION}\nmarket = {MARKET_API_VERSION}",
    dependencies: str = '["demo-sdk>=1.0"]',
    extra: str = "",
    write_manifest: bool = True,
    entry_point_id: str | None = None,
) -> Path:
    plugin_dir = root / directory_name
    pid = directory_name if plugin_id is None else plugin_id
    pkg_mod = f"pkg_{directory_name.replace('-', '_')}"
    pkg_dir = plugin_dir / pkg_mod
    pkg_dir.mkdir(parents=True, exist_ok=True)
    if write_manifest:
        ep_id = pid if entry_point_id is None else entry_point_id
        lines = [
            "[project]",
            f'name = "tradedag-{directory_name}"',
            f'version = "{version}"',
            f'requires-python = "{requires_python}"',
        ]
        if dependencies:
            lines.append(f"dependencies = {dependencies}")
        lines.extend(
            [
                "",
                '[project.entry-points."tradedag.plugins"]',
                f'{ep_id} = "{pkg_mod}:Plugin"',
                "",
                "[tool.tradedag]",
                f'plugin_id = "{pid}"',
                f'name = "{name}"',
                f"framework_version = {framework_version}",
            ]
        )
        if extra:
            lines.append(extra)
        if capabilities is not None:
            lines.extend(["", "[tool.tradedag.capabilities]", capabilities])
        (plugin_dir / PLUGIN_MANIFEST_NAME).write_text("\n".join(lines) + "\n", encoding="utf-8")
    if source is not None:
        (pkg_dir / "__init__.py").write_text(source, encoding="utf-8")
    return plugin_dir


def _valid_plugin_source(*, marker: Path | None = None) -> str:
    touch_code = (
        f'        Path({str(marker)!r}).write_text("called", encoding="utf-8")\n'
        '        raise AssertionError("SHOULD_NOT_BE_CALLED")'
        if marker is not None
        else "        return None"
    )
    return f"""from pathlib import Path
from tradedag_sdk import ConfigField, ConfigValue, Plugin

class Plugin(Plugin):
    def __init__(self, config: dict[str, ConfigValue], context: object) -> None:
{touch_code}

    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        return (
            ConfigField("endpoint", "地址", "text", "服务地址", default="https://example.invalid"),
            ConfigField("token", "令牌", "secret", "访问令牌", required=False),
            ConfigField("retries", "重试次数", "integer", "最大重试次数", default=2),
            ConfigField("enabled", "启用", "boolean", "是否启用", default=True),
            ConfigField("mode", "模式", "choice", "运行模式", choices=("fast", "safe"), default="fast"),
        )

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        endpoint = str(config["endpoint"]).strip()
        if not endpoint.startswith("https://"):
            raise ValueError("地址必须以 https:// 开头")
        updated = dict(config)
        updated["endpoint"] = endpoint
        return updated

    def start(self) -> None:
{touch_code}

    def capability(self, capability_id: str) -> object | None:
{touch_code}

    def close(self) -> None:
{touch_code}
"""


def test_check_plugin_passes_for_all_known_capabilities_without_calling_lifecycle(tmp_path: Path) -> None:
    marker = tmp_path / "lifecycle_called.txt"
    plugin_dir = _write_plugin(tmp_path, "demo_multi", _valid_plugin_source(marker=marker))

    ok, message = check_plugin(plugin_dir)

    assert ok is True
    assert "demo_multi" in message
    assert "综合示例插件" in message
    assert "1.2.3" in message
    assert f"v{FRAMEWORK_VERSION}" in message
    assert ">=3.14" in message
    assert f"terminal:v{TERMINAL_API_VERSION}" in message
    assert f"sources:v{SOURCES_API_VERSION}" in message
    assert f"market:v{MARKET_API_VERSION}" in message
    assert "尚未验证真实外部操作" in message
    assert not marker.exists()

    proc = subprocess.run(
        [sys.executable, "-m", "tradedag_sdk", "check", str(plugin_dir)],
        capture_output=True,
        encoding="utf-8",
        check=False,
        timeout=15,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "demo_multi" in proc.stdout


def test_check_plugin_rejects_unknown_capability_without_leaking_name_or_importing(tmp_path: Path) -> None:
    imported = tmp_path / "unknown_imported.txt"
    plugin_dir = _write_plugin(
        tmp_path,
        "unknown_cap",
        f'from pathlib import Path\nPath({str(imported)!r}).write_text("yes", encoding="utf-8")\n',
        capabilities="CANARY_UNKNOWN_CAP = 1",
    )

    ok, message = check_plugin(plugin_dir)

    assert ok is False
    assert "未注册" in message
    assert "CANARY_UNKNOWN_CAP" not in message
    assert not imported.exists()


def test_check_plugin_rejects_incompatible_capability_versions(tmp_path: Path) -> None:
    cases = (
        ("bad_terminal", "terminal = 7"),
        ("bad_sources", "sources = 1"),
        ("bad_market", "market = 4"),
    )
    for plugin_id, caps in cases:
        plugin_dir = _write_plugin(tmp_path, plugin_id, _valid_plugin_source(), capabilities=caps)
        ok, message = check_plugin(plugin_dir)
        assert ok is False
        assert "不兼容" in message
        assert "未注册" not in message


def test_check_plugin_rejects_missing_dir_file_and_missing_manifest(tmp_path: Path) -> None:
    missing_dir = tmp_path / "CANARY_MISSING_DIR"
    ok_missing, msg_missing = check_plugin(missing_dir)
    assert ok_missing is False
    assert "不存在" in msg_missing
    assert "CANARY_MISSING_DIR" not in msg_missing

    regular_file = tmp_path / "CANARY_FILE.txt"
    regular_file.write_text("not a dir", encoding="utf-8")
    ok_file, msg_file = check_plugin(regular_file)
    assert ok_file is False
    assert "目录" in msg_file
    assert "CANARY_FILE" not in msg_file

    empty_dir = tmp_path / "empty_plugin"
    empty_dir.mkdir()
    ok_empty, msg_empty = check_plugin(empty_dir)
    assert ok_empty is False
    assert "pyproject.toml" in msg_empty

    legacy_v1_dir = _write_plugin(tmp_path, "legacy_v1", _valid_plugin_source(), write_manifest=False)
    ok_v1, msg_v1 = check_plugin(legacy_v1_dir)
    assert ok_v1 is False
    assert "pyproject.toml" in msg_v1

    no_init_dir = tmp_path / "no_init"
    _write_plugin(tmp_path, "no_init", _valid_plugin_source())
    (no_init_dir / "pkg_no_init" / "__init__.py").unlink()
    ok_ni, msg_ni = check_plugin(no_init_dir)
    assert ok_ni is False
    assert "入口模块" in msg_ni


def test_check_plugin_sanitizes_import_and_export_and_manifest_failures(tmp_path: Path) -> None:
    import_err_dir = _write_plugin(
        tmp_path,
        "broken_import",
        'from tradedag_sdk import PluginLoadError\nraise PluginLoadError("CANARY_IMPORT_SECRET")\n',
    )
    ok, msg = check_plugin(import_err_dir)
    assert ok is False
    assert "导入插件模块失败" in msg
    assert "CANARY_IMPORT_SECRET" not in msg

    runtime_err_dir = _write_plugin(
        tmp_path,
        "broken_runtime",
        'raise RuntimeError("CANARY_RUNTIME_SECRET")\n',
    )
    ok_rt, msg_rt = check_plugin(runtime_err_dir)
    assert ok_rt is False
    assert "导入插件模块失败" in msg_rt
    assert "CANARY_RUNTIME_SECRET" not in msg_rt

    no_export_dir = _write_plugin(tmp_path, "no_export", "VALUE = 1\n")
    ok_no, msg_no = check_plugin(no_export_dir)
    assert ok_no is False
    assert "Plugin" in msg_no

    non_subclass_dir = _write_plugin(tmp_path, "not_subclass", "class Plugin:\n    pass\n")
    ok_ns, msg_ns = check_plugin(non_subclass_dir)
    assert ok_ns is False
    assert "Plugin" in msg_ns

    abstract_dir = _write_plugin(tmp_path, "abstract_plugin", "from tradedag_sdk import Plugin\n")
    ok_abs, msg_abs = check_plugin(abstract_dir)
    assert ok_abs is False
    assert "抽象方法" in msg_abs

    mismatch_dir = _write_plugin(
        tmp_path,
        "expected_id",
        _valid_plugin_source(),
        plugin_id="expected_id",
        entry_point_id="CANARY_OTHER_ID",
    )
    ok_mm, msg_mm = check_plugin(mismatch_dir)
    assert ok_mm is False
    assert "入口点" in msg_mm or "plugin_id" in msg_mm
    assert "CANARY_OTHER_ID" not in msg_mm

    bad_fw_dir = _write_plugin(tmp_path, "bad_fw", _valid_plugin_source(), framework_version=99)
    ok_fw, msg_fw = check_plugin(bad_fw_dir)
    assert ok_fw is False
    assert "框架主版本" in msg_fw

    bad_py_compat_dir = _write_plugin(tmp_path, "bad_py_compat", _valid_plugin_source(), requires_python=">=99.0")
    ok_py, msg_py = check_plugin(bad_py_compat_dir)
    assert ok_py is False
    assert "Python" in msg_py

    bad_deps_dir = _write_plugin(tmp_path, "bad_deps", _valid_plugin_source(), dependencies='"not-a-list"')
    ok_dep, msg_dep = check_plugin(bad_deps_dir)
    assert ok_dep is False
    assert "dependencies" in msg_dep

    extra_key_dir = _write_plugin(
        tmp_path, "extra_key", _valid_plugin_source(), extra='CANARY_EXTRA_KEY = "CANARY_VAL"'
    )
    ok_extra, msg_extra = check_plugin(extra_key_dir)
    assert ok_extra is False
    assert "未定义" in msg_extra
    assert "CANARY_EXTRA_KEY" not in msg_extra
    assert "CANARY_VAL" not in msg_extra


def test_check_plugin_sanitizes_config_fields_failures(tmp_path: Path) -> None:
    raising_fields_dir = _write_plugin(
        tmp_path,
        "raising_fields",
        """from tradedag_sdk import ConfigField, ConfigValue, Plugin, PluginLoadError

class Plugin(Plugin):
    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        raise PluginLoadError("CANARY_FIELDS_SECRET")

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        return dict(config)

    def start(self) -> None:
        return None

    def capability(self, capability_id: str) -> object | None:
        return None

    def close(self) -> None:
        return None
""",
        capabilities=f"sources = {SOURCES_API_VERSION}",
    )
    ok_rf, msg_rf = check_plugin(raising_fields_dir)
    assert ok_rf is False
    assert "配置字段" in msg_rf
    assert "CANARY_FIELDS_SECRET" not in msg_rf

    bad_fields_dir = _write_plugin(
        tmp_path,
        "bad_fields",
        """from tradedag_sdk import ConfigField, ConfigValue, Plugin

class Plugin(Plugin):
    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        return (ConfigField("token", "令牌", "secret", "令牌", default="CANARY_SECRET_DEFAULT"),)

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        return dict(config)

    def start(self) -> None:
        return None

    def capability(self, capability_id: str) -> object | None:
        return None

    def close(self) -> None:
        return None
""",
        capabilities=f"market = {MARKET_API_VERSION}",
    )
    ok_bf, msg_bf = check_plugin(bad_fields_dir)
    assert ok_bf is False
    assert "配置字段" in msg_bf
    assert "CANARY_SECRET_DEFAULT" not in msg_bf


def test_check_plugin_validates_config_file_without_leaking_secrets_or_calling_start(tmp_path: Path) -> None:
    marker = tmp_path / "cfg_lifecycle.txt"
    plugin_dir = _write_plugin(tmp_path, "demo_multi", _valid_plugin_source(marker=marker))
    cfg = tmp_path / "valid.json"
    cfg.write_text(
        json.dumps(
            {
                "endpoint": "  https://api.example.invalid  ",
                "token": "CANARY_LIVE_TOKEN",
                "retries": 3,
                "enabled": False,
                "mode": "safe",
            }
        ),
        encoding="utf-8",
    )

    ok, msg = check_plugin(plugin_dir, config_path=cfg)

    assert ok is True
    assert "demo_multi" in msg
    assert "配置校验通过" in msg
    assert "尚未验证真实外部操作" in msg
    assert "CANARY_LIVE_TOKEN" not in msg
    assert not marker.exists()
    assert not any(name.startswith("_plugin_demo_multi_") for name in sys.modules)


def test_check_plugin_sanitizes_config_parse_schema_and_validator_failures(tmp_path: Path) -> None:
    plugin_dir = _write_plugin(tmp_path, "demo_multi", _valid_plugin_source())

    missing_cfg = tmp_path / "CANARY_MISSING_CFG.json"
    ok_missing, msg_missing = check_plugin(plugin_dir, config_path=missing_cfg)
    assert ok_missing is False
    assert "无法读取配置文件" in msg_missing
    assert "CANARY_MISSING_CFG" not in msg_missing

    broken_json = tmp_path / "broken.json"
    broken_json.write_text('{"token": "CANARY_BROKEN_JSON"', encoding="utf-8")
    ok_json, msg_json = check_plugin(plugin_dir, config_path=broken_json)
    assert ok_json is False
    assert "JSON" in msg_json
    assert "CANARY_BROKEN_JSON" not in msg_json

    list_json = tmp_path / "list.json"
    list_json.write_text('["CANARY_LIST_SECRET"]', encoding="utf-8")
    ok_list, msg_list = check_plugin(plugin_dir, config_path=list_json)
    assert ok_list is False
    assert "JSON 对象" in msg_list
    assert "CANARY_LIST_SECRET" not in msg_list

    unknown_cfg = tmp_path / "unknown.json"
    unknown_cfg.write_text('{"CANARY_KEY": "CANARY_UNKNOWN_VAL"}', encoding="utf-8")
    ok_unk, msg_unk = check_plugin(plugin_dir, config_path=unknown_cfg)
    assert ok_unk is False
    assert "未声明的配置字段" in msg_unk
    assert "CANARY_KEY" not in msg_unk
    assert "CANARY_UNKNOWN_VAL" not in msg_unk

    bad_type_cfg = tmp_path / "bad_type.json"
    bad_type_cfg.write_text('{"retries": true, "token": "CANARY_TYPE_SECRET"}', encoding="utf-8")
    ok_type, msg_type = check_plugin(plugin_dir, config_path=bad_type_cfg)
    assert ok_type is False
    assert "类型" in msg_type
    assert "CANARY_TYPE_SECRET" not in msg_type

    bad_choice_cfg = tmp_path / "bad_choice.json"
    bad_choice_cfg.write_text('{"mode": "CANARY_CHOICE"}', encoding="utf-8")
    ok_choice, msg_choice = check_plugin(plugin_dir, config_path=bad_choice_cfg)
    assert ok_choice is False
    assert "选项" in msg_choice
    assert "CANARY_CHOICE" not in msg_choice

    bad_val_cfg = tmp_path / "bad_val.json"
    bad_val_cfg.write_text('{"endpoint": "http://CANARY_ENDPOINT", "token": "CANARY_TOKEN"}', encoding="utf-8")
    ok_val, msg_val = check_plugin(plugin_dir, config_path=bad_val_cfg)
    assert ok_val is False
    assert "插件专属校验" in msg_val
    assert "CANARY_ENDPOINT" not in msg_val
    assert "CANARY_TOKEN" not in msg_val

    leaking_validator_dir = _write_plugin(
        tmp_path,
        "leaking_val",
        """from tradedag_sdk import ConfigField, ConfigValue, Plugin, PluginConfigError

class Plugin(Plugin):
    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        return (ConfigField("token", "令牌", "secret", "访问令牌"),)

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        raise PluginConfigError(f"leaked={config['token']}")

    def start(self) -> None:
        return None

    def capability(self, capability_id: str) -> object | None:
        return None

    def close(self) -> None:
        return None
""",
        capabilities=f"sources = {SOURCES_API_VERSION}",
    )
    leak_cfg = tmp_path / "leak.json"
    leak_cfg.write_text('{"token": "CANARY_VALIDATOR_EXC_SECRET"}', encoding="utf-8")
    ok_leak, msg_leak = check_plugin(leaking_validator_dir, config_path=leak_cfg)
    assert ok_leak is False
    assert "插件专属校验" in msg_leak
    assert "CANARY_VALIDATOR_EXC_SECRET" not in msg_leak


def test_cli_help_and_usage_errors_are_clear_chinese(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as root_help:
        cli_main(["--help"])
    root_out = capsys.readouterr().out
    assert root_help.value.code == 0
    assert "用法：" in root_out
    assert "工作台通用插件离线契约检查工具" in root_out
    assert "显示此帮助信息并退出" in root_out
    assert "usage:" not in root_out.lower()
    assert "show this help message" not in root_out.lower()

    with pytest.raises(SystemExit) as sub_help:
        cli_main(["check", "--help"])
    sub_out = capsys.readouterr().out
    assert sub_help.value.code == 0
    assert "用法：" in sub_out
    assert "插件目录" in sub_out
    assert "--config" in sub_out
    assert "start()" in sub_out
    assert "usage:" not in sub_out.lower()
    assert "show this help message" not in sub_out.lower()

    plugin_dir = _write_plugin(tmp_path, "demo_multi", _valid_plugin_source())
    bad_invocations = (
        [],
        ["unknown_cmd", "CANARY_ARG"],
        ["check"],
        ["check", str(plugin_dir), "--unknown-flag", "CANARY_FLAG"],
        ["check", str(plugin_dir), "--config"],
    )
    for argv in bad_invocations:
        with pytest.raises(SystemExit) as exited:
            cli_main(argv)
        captured = capsys.readouterr()
        assert exited.value.code == 2
        assert "用法：" in captured.err
        assert "参数" in captured.err
        assert "CANARY_ARG" not in captured.err
        assert "CANARY_FLAG" not in captured.err
        assert "usage:" not in captured.err.lower()
        assert "unrecognized arguments" not in captured.err.lower()
        assert "the following arguments are required" not in captured.err.lower()


def test_cli_main_checks_all_capabilities_and_optional_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    marker = tmp_path / "cli_started.txt"
    plugin_dir = _write_plugin(tmp_path, "demo_multi", _valid_plugin_source(marker=marker))
    cfg = tmp_path / "ok.json"
    cfg.write_text('{"endpoint": "https://api.example.invalid", "token": "CANARY_CLI_OK"}', encoding="utf-8")

    code_no_cfg = cli_main(["check", str(plugin_dir)])
    out_no_cfg = capsys.readouterr().out
    assert code_no_cfg == 0
    assert "demo_multi" in out_no_cfg
    assert "综合示例插件" in out_no_cfg
    assert f"sources:v{SOURCES_API_VERSION}" in out_no_cfg
    assert f"market:v{MARKET_API_VERSION}" in out_no_cfg
    assert f"terminal:v{TERMINAL_API_VERSION}" in out_no_cfg
    assert "尚未验证真实外部操作" in out_no_cfg
    assert not marker.exists()

    code_cfg = cli_main(["check", str(plugin_dir), "--config", str(cfg)])
    out_cfg = capsys.readouterr().out
    assert code_cfg == 0
    assert "配置校验通过" in out_cfg
    assert "CANARY_CLI_OK" not in out_cfg
    assert not marker.exists()

    bad_cfg = tmp_path / "bad.json"
    bad_cfg.write_text('{"endpoint": "http://bad", "token": "CANARY_CLI_SECRET"}', encoding="utf-8")
    code_fail = cli_main(["check", str(plugin_dir), "--config", str(bad_cfg)])
    out_fail = capsys.readouterr().out
    assert code_fail == 1
    assert "检查失败" in out_fail
    assert "CANARY_CLI_SECRET" not in out_fail
    assert not marker.exists()


def test_check_plugin_rejects_bad_manifest_fields_and_non_callable_methods(tmp_path: Path) -> None:
    non_callable = _valid_plugin_source().replace(
        "    @classmethod\n    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:\n"
        '        endpoint = str(config["endpoint"]).strip()\n'
        '        if not endpoint.startswith("https://"):\n'
        '            raise ValueError("地址必须以 https:// 开头")\n'
        "        updated = dict(config)\n"
        '        updated["endpoint"] = endpoint\n'
        "        return updated",
        '    validate_config = "not-callable"',
    )
    cases: tuple[tuple[Path, str], ...] = (
        (_write_plugin(tmp_path, "empty_name", _valid_plugin_source(), name="   "), "名称"),
        (_write_plugin(tmp_path, "empty_ver", _valid_plugin_source(), version=""), "版本号"),
        (_write_plugin(tmp_path, "bool_fw", _valid_plugin_source(), framework_version="true"), "框架主版本"),
        (_write_plugin(tmp_path, "empty_caps", _valid_plugin_source(), capabilities=""), "能力"),
        (_write_plugin(tmp_path, "bool_cap_ver", _valid_plugin_source(), capabilities="market = true"), "能力"),
        (_write_plugin(tmp_path, "non_callable_validator", non_callable), "抽象方法"),
    )
    for plugin_dir, expected_fragment in cases:
        ok, msg = check_plugin(plugin_dir)
        assert ok is False, f"{plugin_dir.name} 应失败"
        assert expected_fragment in msg


def test_check_plugin_rejects_missing_required_and_bad_validator_return_and_cleans_submodules(
    tmp_path: Path,
) -> None:
    helper_dir = tmp_path / "rel_pkg"
    _write_plugin(
        tmp_path,
        "rel_pkg",
        """from tradedag_sdk import ConfigField, ConfigValue, Plugin
from .helper import DEFAULT_LABEL

class Plugin(Plugin):
    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        return (ConfigField("api_key", DEFAULT_LABEL, "secret", "密钥"),)

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        return dict(config)

    def start(self) -> None:
        return None

    def capability(self, capability_id: str) -> object | None:
        return None

    def close(self) -> None:
        return None
""",
        name="相对导入插件",
        version="0.1.0",
        capabilities=f"sources = {SOURCES_API_VERSION}",
    )
    (helper_dir / "pkg_rel_pkg" / "helper.py").write_text('DEFAULT_LABEL = "密钥"\n', encoding="utf-8")

    missing_req = tmp_path / "missing_req.json"
    missing_req.write_text("{}", encoding="utf-8")
    ok_mr, msg_mr = check_plugin(helper_dir, config_path=missing_req)
    assert ok_mr is False
    assert "缺少必要配置" in msg_mr

    blank_req = tmp_path / "blank_req.json"
    blank_req.write_text('{"api_key": "   "}', encoding="utf-8")
    ok_br, msg_br = check_plugin(helper_dir, config_path=blank_req)
    assert ok_br is False
    assert "不能为空" in msg_br

    ok_rel, msg_rel = check_plugin(helper_dir)
    assert ok_rel is True
    assert "相对导入插件" in msg_rel
    assert not any(name.startswith("_plugin_rel_pkg_") for name in sys.modules)

    bad_return_dir = _write_plugin(
        tmp_path,
        "bad_ret",
        """from tradedag_sdk import ConfigField, ConfigValue, Plugin

class Plugin(Plugin):
    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        return (ConfigField("host", "主机", "text", "主机"),)

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        return {"host": config["host"], "CANARY_EXTRA": "CANARY_RET_SECRET"}

    def start(self) -> None:
        return None

    def capability(self, capability_id: str) -> object | None:
        return None

    def close(self) -> None:
        return None
""",
        capabilities=f"market = {MARKET_API_VERSION}",
    )
    ret_cfg = tmp_path / "ret.json"
    ret_cfg.write_text('{"host": "127.0.0.1"}', encoding="utf-8")
    ok_ret, msg_ret = check_plugin(bad_return_dir, config_path=ret_cfg)
    assert ok_ret is False
    assert "未声明的字段" in msg_ret
    assert "CANARY_EXTRA" not in msg_ret
    assert "CANARY_RET_SECRET" not in msg_ret


def test_check_plugin_isolates_system_exit_during_import_fields_and_validate_config(tmp_path: Path) -> None:
    exit_import_dir = _write_plugin(
        tmp_path,
        "exit_import",
        'import sys\nsys.exit("CANARY_SYS_EXIT_IMPORT")\n',
    )
    ok_imp, msg_imp = check_plugin(exit_import_dir)
    assert ok_imp is False
    assert "导入插件模块失败" in msg_imp
    assert "CANARY_SYS_EXIT_IMPORT" not in msg_imp

    exit_fields_dir = _write_plugin(
        tmp_path,
        "exit_fields",
        """import sys
from tradedag_sdk import ConfigField, ConfigValue, Plugin

class Plugin(Plugin):
    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        sys.exit("CANARY_SYS_EXIT_FIELDS")

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        return dict(config)

    def start(self) -> None:
        return None

    def capability(self, capability_id: str) -> object | None:
        return None

    def close(self) -> None:
        return None
""",
        capabilities=f"sources = {SOURCES_API_VERSION}",
    )
    ok_f, msg_f = check_plugin(exit_fields_dir)
    assert ok_f is False
    assert "配置字段" in msg_f
    assert "CANARY_SYS_EXIT_FIELDS" not in msg_f

    exit_validate_dir = _write_plugin(
        tmp_path,
        "exit_validate",
        """import sys
from tradedag_sdk import ConfigField, ConfigValue, Plugin

class Plugin(Plugin):
    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        return (ConfigField("token", "令牌", "secret", "令牌", required=False),)

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        sys.exit("CANARY_SYS_EXIT_VALIDATE")

    def start(self) -> None:
        return None

    def capability(self, capability_id: str) -> object | None:
        return None

    def close(self) -> None:
        return None
""",
        capabilities=f"sources = {SOURCES_API_VERSION}",
    )
    cfg = tmp_path / "exit_validate.json"
    cfg.write_text('{"token": "ok"}', encoding="utf-8")
    ok_v, msg_v = check_plugin(exit_validate_dir, config_path=cfg)
    assert ok_v is False
    assert "插件专属校验" in msg_v
    assert "CANARY_SYS_EXIT_VALIDATE" not in msg_v


def test_builtin_example_plugins_pass_offline_check_and_lifecycle() -> None:
    examples_root = Path(__file__).resolve().parents[2] / "examples"
    cases: tuple[tuple[Path, str, dict[str, str | int | bool], type], ...] = (
        (examples_root / "terminal_plugins" / "demo", "terminal", {"account_id": "DEMO-001"}, TerminalCapability),
        (examples_root / "source_plugins" / "demo", "sources", {}, SourcesCapability),
        (examples_root / "market_plugins" / "demo", "market", {}, MarketCapability),
    )
    for plugin_dir, capability_id, config, expected_type in cases:
        ok, message = check_plugin(plugin_dir)
        assert ok is True, f"{plugin_dir} 检查失败：{message}"
        assert f"{capability_id}:" in message

        descriptor = load_plugin(plugin_dir)
        normalized = normalize_config(descriptor.plugin_class, config)
        instance = descriptor.plugin_class(normalized, PluginContext(clock=SystemClock()))
        instance.start()
        try:
            capability = instance.capability(capability_id)
            assert isinstance(capability, expected_type)
        finally:
            instance.close()
