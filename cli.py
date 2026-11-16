"""
源码命令入口；显式初始化、唯一 runtime/HTTP 装配及维护命令形状。
"""

import argparse
import os
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from importlib.resources import files
from pathlib import Path
from typing import NoReturn, Protocol
from uuid import uuid4

from app.config import IMPLEMENTATIONS, load_configuration
from app.data_directory import DataDirectory
from app.permissions import restrict_to_current_user
from contracts.configuration import ConfigurationSnapshot, PoolConfiguration
from contracts.errors import ContractViolation, StorageUnavailable
from contracts.portfolio import Ledger


class Maintenance(Protocol):
    """
    #54 注入停机维护实现；同一目录锁与新格式身份不能绕过。
    """

    def run(self, command: str, directory: Path, backup: Path | None) -> str:
        """
        完成后返回中文结果，失败抛脱敏合同错误，不能返回虚假成功。
        """
        ...


class ChineseParser(argparse.ArgumentParser):
    """
    帮助及参数错误中文，不回显可能包含秘密的非法参数值。
    """

    def error(self, message: str) -> NoReturn:
        """
        非法参数退出码为2，具体可用形状由中文帮助提供。
        """
        self.print_usage(sys.stderr)
        self.exit(2, "参数非法或缺少必要参数，请使用 --help 查看命令帮助。\n")


def default_data_directory() -> Path:
    """
    先选本机目录再读取配置；不接受旧 TRADING_* 路径重定向。
    """
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData/Local"))) / "LightweightTrading"
    return Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share"))) / "lightweight-trading"


def initialize(directory: Path) -> None:
    """
    只在空目录初始化；未配置终端不虚构账户，来源秘密明确为空。
    """
    from storage.sqlite.repositories import SQLiteStorage

    with DataDirectory(directory):
        configuration = PoolConfiguration("初始股池", "auction_long", 1, False, "09:30", "15:00", 30, "source")
        snapshot = ConfigurationSnapshot(
            str(uuid4()), 1, "pool-1", configuration.source, Decimal(0), (), 0, False, configuration, datetime.now(UTC)
        )
        path = directory / "config.toml"
        text = '\n[program]\nmode = "production"\noperation_timeout_seconds = 5\nhost = "127.0.0.1"\nport = 8765\n'
        for section, implementation in IMPLEMENTATIONS.items():
            text += f'\n[{section}]\nimplementation = "{implementation}"\n'
            if section == "pools":
                text += 'token = ""\ntimeout_seconds = 5\n'
            elif section == "market":
                text += 'host = "127.0.0.1"\nport = 7709\n'
            elif section == "terminal":
                text += "configured = false\ntimeout_seconds = 5\n"
        restrict_to_current_user(directory)
        storage = SQLiteStorage.initialize(directory, snapshot, Ledger(Decimal(0)), local_configuration=text)
        storage.close()
        restrict_to_current_user(path)
        restrict_to_current_user(directory / "trading.sqlite3")
        load_configuration(directory, environment={})


def static_directory() -> Path:
    """
    优先使用新 web 安装资源锚点；#55 切换前沿用已构建源码资源。
    """
    root = Path(str(files("web").joinpath("static")))
    return root if (root / "index.html").is_file() else Path(__file__).resolve().parent / "backend/trading/static"


def main(argv: Sequence[str] | None = None, *, maintenance: Maintenance | None = None) -> int:
    """
    返回0表示完成、1表示启动或维护失败；非法参数由解析器返回2。
    """
    parser = ChineseParser(description="本机单账户交易管理核心", usage="python -m cli 命令 [选项]", add_help=False)
    parser._positionals.title = "命令"
    parser._optionals.title = "选项"
    parser.add_argument(
        "command",
        choices=["init", "migrate", "serve", "backup", "restore"],
        help="显式初始化、迁移、启动、停机备份或恢复",
    )
    parser.add_argument("--help", "-h", action="help", help="显示中文帮助后退出")
    parser.add_argument("--config", type=Path, help="所选本机目录中的 config.toml 路径")
    parser.add_argument("--data-dir", type=Path, help="明确选择本机数据目录，先于配置读取")
    parser.add_argument("--backup", type=Path, help="停机恢复所用的完整备份目录")
    parser.add_argument("--host", help="覆盖program.host，仅允许127.0.0.1")
    parser.add_argument("--port", type=int, help="覆盖program.port，1024至65535")
    args = parser.parse_args(argv)
    try:
        if (
            args.host is not None
            and args.host != "127.0.0.1"
            or args.port is not None
            and not 1024 <= args.port <= 65535
        ):
            raise ContractViolation("管理服务仅允许监听本机127.0.0.1，端口须为1024至65535。")
        if args.config is not None and (
            args.config.name != "config.toml"
            or args.data_dir is not None
            and args.config.parent.resolve() != args.data_dir.resolve()
        ):
            raise ContractViolation("--config 必须为已选本机目录的 config.toml，不能重定向目录。")
        directory = (args.data_dir or (args.config.parent if args.config else default_data_directory())).resolve()
        if args.command == "init":
            initialize(directory)
            print("初始化完成；终端与来源凭据未配置，自动买入和自动卖出均已关闭。")
        elif args.command in ("migrate", "backup", "restore"):
            if args.command == "restore" and args.backup is None:
                raise ContractViolation("恢复必须通过 --backup 明确指定备份目录。")
            if maintenance is None:
                from app.maintenance import MaintenanceService

                maintenance = MaintenanceService()
            print(maintenance.run(args.command, directory, args.backup))
        else:
            import uvicorn

            from app.assembly import SystemClock
            from app.runtime import Runtime
            from contracts.common import Deadline
            from management.api import create_app
            from storage.config import DATABASE_VERSION

            config = load_configuration(directory)
            host, port = args.host or config.host, args.port or config.port
            runtime = Runtime(directory)
            clock = SystemClock()
            try:
                runtime.start()
                app = create_app(
                    runtime.core,
                    port=port,
                    deployment={
                        "host": host,
                        "port": port,
                        "data_dir": str(directory),
                        "workers": 1,
                        "schema_revision": str(DATABASE_VERSION),
                        "source_credentials_configured": bool(config.source.token),
                    },
                    static_root=static_directory(),
                )
                server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, workers=1, access_log=False))
                server.run()
                return 0 if server.started else 1
            finally:
                if not runtime.close(Deadline(clock.monotonic() + 5)):
                    print("关闭等待已到期，仍在托管在途工作并保留资源。", file=sys.stderr)
    except (ContractViolation, StorageUnavailable) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (OSError, ValueError):
        print("本机目录、参数或服务启动失败，请检查配置和端口。", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
