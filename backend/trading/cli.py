import argparse
import sys
from pathlib import Path

from trading.config import StartupError, load_settings
from trading.deployment import initialize_database, migrate_database


def main() -> int:
    parser = argparse.ArgumentParser(description="本机单账户交易管理核心")
    parser.add_argument(
        "command", choices=["init", "migrate", "serve"], help="显式初始化、迁移或启动"
    )
    parser.add_argument("--config", type=Path, help="本机 TOML 部署配置路径")
    args = parser.parse_args()
    try:
        settings = load_settings(args.config)
        if args.command == "init":
            initialize_database(settings)
            print("初始化完成，自动买入和自动卖出均已关闭。")
        elif args.command == "migrate":
            migrate_database(settings)
            print("数据库迁移检查完成。")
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
