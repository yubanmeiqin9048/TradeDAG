import argparse
import sys
from pathlib import Path

from trading.config import StartupError, load_settings
from trading.deployment import (
    backup_data,
    initialize_database,
    migrate_database,
    restore_data,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="本机单账户交易管理核心")
    parser.add_argument(
        "command",
        choices=["init", "migrate", "serve", "backup", "restore"],
        help="显式初始化、迁移、启动、停机备份或恢复",
    )
    parser.add_argument("--config", type=Path, help="本机 TOML 部署配置路径")
    parser.add_argument("--backup", type=Path, help="停机恢复所用的完整备份目录")
    args = parser.parse_args()
    try:
        settings = load_settings(args.config)
        if args.command == "init":
            initialize_database(settings)
            print("初始化完成，自动买入和自动卖出均已关闭。")
        elif args.command == "migrate":
            migrate_database(settings)
            print("数据库迁移检查完成。")
        elif args.command == "backup":
            print(f"停机备份完成：{backup_data(settings)}")
        elif args.command == "restore":
            if args.backup is None:
                raise StartupError("恢复必须通过 --backup 明确指定备份目录。")
            preserved = restore_data(settings, args.backup)
            print(
                f"恢复完成，当前数据副本：{preserved}；自动买卖关闭，须补核后明确恢复。"
            )
        else:
            import uvicorn

            from trading.api import create_app

            server = uvicorn.Server(
                uvicorn.Config(
                    create_app(settings),
                    host="127.0.0.1",
                    port=settings.port,
                    workers=1,
                    access_log=False,
                )
            )
            server.run()
            return 0 if server.started else 1
    except StartupError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0
