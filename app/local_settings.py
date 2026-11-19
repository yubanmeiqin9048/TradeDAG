"""
本机 config.toml 的可编辑设置：选股来源、行情、终端、因子目录和运行进程。

所有修改在替换文件前校验整份配置；秘密只写不读，页面状态只报告是否已配置。
"""

import contextlib
import json
import math
import re
import tomllib
from pathlib import Path

from app.config import load_configuration, parse_configuration
from app.permissions import restrict_to_current_user
from contracts.errors import ContractViolation, StorageUnavailable
from contracts.lifecycle import ExecutionMode
from contracts.management import LocalSettingsUpdate

_SECTION = re.compile(r"^\s*\[\s*([a-z_]+)\s*\]\s*(?:#.*)?$")
_TABLE = re.compile(r"^\s*\[")


def _key_line(key: str) -> re.Pattern[str]:
    return re.compile(rf"^\s*{re.escape(key)}\s*=")


def _section_name(line: str) -> str | None:
    match = _SECTION.match(line.rstrip("\r\n"))
    return match.group(1) if match else None


def _positive(value: float, label: str) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ContractViolation(f"{label}必须为有限正数。")
    return float(value)


def _text(value: str | None, label: str, *, limit: int = 512) -> str:
    if value is None:
        return ""
    result = value.strip()
    if len(result) > limit:
        raise ContractViolation(f"{label}长度不能超过 {limit} 个字符。")
    if any(ord(character) < 32 or ord(character) == 127 for character in result):
        raise ContractViolation(f"{label}不能包含控制字符。")
    return result


class LocalSettingsStore:
    """
    本机配置文件的显式字段更新；不返回 token 或终端账户，保存后须重启生效。
    """

    def __init__(self, directory: Path) -> None:
        self._directory = directory
        self._path = directory / "config.toml"
        self._restart_required = False

    def status(self) -> dict[str, object]:
        """
        返回设置页可编辑的脱敏状态；秘密字段只报告 configured/account_configured。
        """
        config = load_configuration(self._directory)
        return {
            "available": True,
            "restart_required": self._restart_required,
            "message": (
                "已保存到本机配置，重启程序后生效。" if self._restart_required else "修改本机配置后须重启程序。"
            ),
            "source": {
                "configured": bool(config.source.token),
                "timeout_seconds": config.source.timeout_seconds,
            },
            "market": {"host": config.market.host, "port": config.market.port},
            "terminal": {
                "configured": config.terminal.configured,
                "account_configured": bool(config.terminal.account_id),
                "path": str(config.terminal.path) if config.terminal.path else None,
                "timeout_seconds": config.terminal.timeout_seconds,
            },
            "factors": {
                "directory": str(config.factor_directory) if config.factor_directory else None,
            },
            "program": {
                "host": config.host,
                "mode": config.mode.value,
                "operation_timeout_seconds": config.operation_timeout_seconds,
                "port": config.port,
            },
        }

    def save(self, update: LocalSettingsUpdate) -> dict[str, object]:
        """
        校验并写入全部可编辑段；只替换对应键行，保留其他字段和注释。
        """
        config = load_configuration(self._directory)
        try:
            original = self._path.read_text(encoding="utf-8")
        except OSError:
            raise StorageUnavailable("本机配置无法读取，请检查数据目录权限。") from None

        api_key = config.source.token if update.api_key is None else _text(update.api_key, "API Key")
        source_timeout = _positive(update.source_timeout_seconds, "选股来源超时")

        market_host = _text(update.market_host, "行情主机", limit=255)
        market_port = update.market_port
        if bool(market_host) != (market_port is not None):
            raise ContractViolation("行情主机和端口须同时填写，或同时留空使用默认列表。")
        if market_port is not None and not 1 <= market_port <= 65535:
            raise ContractViolation("行情端口必须在 1 至 65535 之间。")

        if update.terminal_configured:
            account = (
                config.terminal.account_id
                if update.terminal_account_id is None
                else _text(update.terminal_account_id, "终端账户", limit=128)
            )
            raw_path = update.terminal_path
            path = (
                str(config.terminal.path)
                if raw_path is None and config.terminal.path is not None
                else (raw_path or "").strip()
            )
            if not account:
                raise ContractViolation("启用交易终端时必须填写账户。")
            if not path or not Path(path).is_absolute():
                raise ContractViolation("启用交易终端时必须填写绝对路径。")
            if len(path) > 4096 or any(ord(character) < 32 for character in path):
                raise ContractViolation("交易终端路径无效。")
        else:
            account = ""
            path = ""
        terminal_timeout = _positive(update.terminal_timeout_seconds, "终端超时")

        factors_directory = (update.factors_directory or "").strip()
        if factors_directory and not Path(factors_directory).is_absolute():
            raise ContractViolation("因子目录必须为绝对路径。")

        try:
            mode = ExecutionMode(update.program_mode)
        except ValueError:
            raise ContractViolation("运行模式无效。") from None
        operation_timeout = _positive(update.operation_timeout_seconds, "操作超时")
        if type(update.port) is not int or not 1024 <= update.port <= 65535:
            raise ContractViolation("监听端口必须在 1024 至 65535 之间。")

        sections: dict[str, dict[str, str | None]] = {
            "program": {
                "mode": json.dumps(mode.value),
                "operation_timeout_seconds": str(operation_timeout),
                "port": str(update.port),
            },
            "pools": {
                "token": json.dumps(api_key, ensure_ascii=False),
                "timeout_seconds": str(source_timeout),
            },
            "market": {
                "host": json.dumps(market_host, ensure_ascii=False) if market_host else None,
                "port": str(market_port) if market_port is not None else None,
            },
            "terminal": {
                "configured": "true" if update.terminal_configured else "false",
                "account_id": json.dumps(account, ensure_ascii=False) if account else None,
                "path": json.dumps(path, ensure_ascii=False) if path else None,
                "timeout_seconds": str(terminal_timeout),
            },
            "factors": {
                "directory": json.dumps(factors_directory, ensure_ascii=False) if factors_directory else None,
            },
        }
        updated = self._apply(original, sections)
        try:
            tomllib.loads(updated)
            parse_configuration(self._directory, updated)
        except (ValueError, TypeError):
            raise ContractViolation("本机配置更新后 TOML 无效，未写入。") from None
        except ContractViolation as exc:
            raise ContractViolation(f"本机配置未写入：{exc}") from None
        self._write(updated)
        self._restart_required = True
        return self.status()

    def _apply(self, original: str, sections: dict[str, dict[str, str | None]]) -> str:
        lines = original.splitlines(keepends=True)
        newline = "\r\n" if "\r\n" in original else "\n"
        for section, values in sections.items():
            header = next(
                (index for index, line in enumerate(lines) if _section_name(line) == section),
                None,
            )
            if header is None:
                raise ContractViolation(f"本机配置缺少 [{section}] 段，未写入。")
            insert_at = header + 1
            for key, value in values.items():
                end = next((index for index in range(header + 1, len(lines)) if _TABLE.match(lines[index])), len(lines))
                index = next((index for index in range(header + 1, end) if _key_line(key).match(lines[index])), None)
                if value is None:
                    if index is not None:
                        del lines[index]
                        if index < insert_at:
                            insert_at -= 1
                    continue
                line = f"{key} = {value}{newline}"
                if index is None:
                    lines.insert(insert_at, line)
                    insert_at += 1
                else:
                    lines[index] = line
        return "".join(lines)

    def _write(self, text: str) -> None:
        temporary = self._path.with_name(f"{self._path.name}.tmp")
        try:
            temporary.write_text(text, encoding="utf-8", newline="")
            restrict_to_current_user(temporary)
            temporary.replace(self._path)
        except OSError:
            with contextlib.suppress(OSError):
                temporary.unlink(missing_ok=True)
            raise StorageUnavailable("本机配置保存失败，请检查本机目录权限。") from None
