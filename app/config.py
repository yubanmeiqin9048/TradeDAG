"""
本机 TOML 总表及实现组合校验；只输出脱敏视图，不产生业务快照。
"""

import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from math import isfinite
from pathlib import Path
from typing import Any

from contracts.errors import ContractViolation
from contracts.lifecycle import ExecutionMode
from market.config import MarketConfig
from pools.adapters.pool_source import SourceConfiguration
from terminal.config import XiadanConfig

IMPLEMENTATIONS = {
    "storage": "sqlite",
    "pools": "gushi",
    "factors": "builtin_local",
    "market": "eltdx_baostock",
    "market_rules": "ordinary_a",
    "portfolio": "ledger",
    "execution_rules": "ordinary_a",
    "terminal": "xiadan",
}
# 旧版本写入了 [acceptance] 段；读取时保留兼容，但不再要求或使用该段。
LEGACY_SECTIONS = {"acceptance"}
IDENTITY_FIELDS = {"format", "configuration_version", "database_version", "instance_id"}


@dataclass(frozen=True)
class LocalConfiguration:
    """
    启动后固定的实现选择；凭据不进入 repr、公开状态或业务配置。
    """

    directory: Path
    mode: ExecutionMode
    operation_timeout_seconds: float
    source: SourceConfiguration = field(repr=False)
    market: MarketConfig
    terminal: XiadanConfig = field(repr=False)
    factor_directory: Path | None
    host: str = "127.0.0.1"
    port: int = 8765

    def view(self) -> dict[str, object]:
        """
        返回管理可展示的脱敏本机状态，不携带完整账户或秘密。
        """
        return {
            "mode": self.mode.value,
            "implementations": dict(IMPLEMENTATIONS),
            "source_credentials_configured": bool(self.source.token),
            "account_configured": bool(self.terminal.account_id),
            "operation_timeout_seconds": self.operation_timeout_seconds,
            "host": self.host,
            "port": self.port,
        }


def _section(
    raw: dict[str, Any],
    name: str,
    required: set[str],
    optional: set[str] | None = None,
) -> dict[str, Any]:
    values = raw.get(name)
    if not isinstance(values, dict) or not required <= values.keys() or values.keys() - required - (optional or set()):
        raise ContractViolation(f"{name}：字段缺失或未知，请使用分段本机配置。")
    if name in IMPLEMENTATIONS and values["implementation"] != IMPLEMENTATIONS[name]:
        raise ContractViolation(f"{name}.implementation：不支持的实现选择。")
    return values


def load_configuration(directory: Path, *, environment: Mapping[str, str] | None = None) -> LocalConfiguration:
    """
    先由调用方选定本机目录，再读取其配置；文件不能重定向数据目录。

    :raises ContractViolation: 旧别名、未知字段、非法值或实现组合；不回显输入值。
    """
    resolved = directory.resolve()
    try:
        text = (resolved / "config.toml").read_text(encoding="utf-8")
    except (OSError, ValueError):
        raise ContractViolation("本机配置缺失或 TOML 无效，请在独立本机目录显式初始化。") from None
    return parse_configuration(resolved, text, environment=environment)


def parse_configuration(
    directory: Path, text: str, *, environment: Mapping[str, str] | None = None
) -> LocalConfiguration:
    """
    校验一段已读取的本机配置文本，不写文件；供设置页在替换前验证整份配置。
    """
    environment = os.environ if environment is None else environment
    if any(key.startswith("TRADING_") for key in environment):
        raise ContractViolation("旧 TRADING_* 环境别名已取消，请使用分段本机配置。")
    resolved = directory.resolve()
    if str(directory).startswith(("\\\\", "//")):
        raise ContractViolation("数据目录必须位于本机磁盘。")
    try:
        raw = tomllib.loads(text)
    except (OSError, ValueError):
        raise ContractViolation("本机配置缺失或 TOML 无效，请在独立本机目录显式初始化。") from None
    if raw.keys() - {"program", *IMPLEMENTATIONS, *IDENTITY_FIELDS, *LEGACY_SECTIONS}:
        raise ContractViolation("本机配置存在未知或旧扁平字段，请使用分段配置。")
    if any(not isinstance(raw.get(name), dict) for name in LEGACY_SECTIONS if name in raw):
        raise ContractViolation("本机配置的旧分段字段无效，请使用分段配置。")
    program = _section(raw, "program", {"mode", "operation_timeout_seconds"}, {"host", "port"})
    source = _section(raw, "pools", {"implementation", "token", "timeout_seconds"})
    market = _section(raw, "market", {"implementation"}, {"host", "port"})
    terminal = _section(raw, "terminal", {"implementation", "timeout_seconds"}, {"configured", "account_id", "path"})
    factors = _section(raw, "factors", {"implementation"}, {"directory"})
    for name in ("storage", "market_rules", "portfolio", "execution_rules"):
        _section(raw, name, {"implementation"})
    try:
        mode = ExecutionMode(program["mode"])
        host = program.get("host", "127.0.0.1")
        port = program.get("port", 8765)
        timeout = program["operation_timeout_seconds"]
        if type(timeout) not in (int, float) or not isfinite(timeout) or timeout <= 0:
            raise ValueError
        source_config = SourceConfiguration(source["token"], source["timeout_seconds"])
        market_config = MarketConfig(market.get("host"), market.get("port"))
        configured = terminal.get("configured", True)
        if type(configured) is not bool:
            raise ValueError
        terminal_config = XiadanConfig(
            terminal.get("account_id", ""),
            Path(terminal["path"]) if "path" in terminal else None,
            terminal["timeout_seconds"],
            configured,
        )
        local = Path(factors["directory"]) if "directory" in factors else None
    except (ValueError, TypeError, AttributeError):
        raise ContractViolation("本机模块字段或模式无效，请检查连接、路径与时间预算。") from None
    if host != "127.0.0.1" or type(port) is not int or not 1024 <= port <= 65535:
        raise ContractViolation("program.host/port：仅允许本机127.0.0.1和1024至65535端口。")
    if (
        terminal_config.configured
        and (not terminal_config.path or not terminal_config.path.is_absolute())
        or local is not None
        and not local.is_absolute()
    ):
        raise ContractViolation("本机实现路径必须为绝对路径。")
    return LocalConfiguration(
        resolved, mode, float(timeout), source_config, market_config, terminal_config, local, host, port
    )
