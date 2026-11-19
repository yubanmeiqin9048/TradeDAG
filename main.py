"""
Windows 源码入口：在同一运行生命周期内恢复核心、开放本机 Web 并收尾。
"""

import argparse
import os
import signal
import sys
from collections.abc import Sequence
from pathlib import Path
from threading import current_thread, main_thread
from typing import NoReturn

import uvicorn

from app.assembly import SystemClock
from app.local_settings import LocalSettingsStore
from app.runtime import Assembly, Runtime
from contracts.common import Deadline
from contracts.errors import ContractViolation, StorageUnavailable
from management.api import create_app
from management.presets import FactorPresetStore
from storage.config import DATABASE_VERSION


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(2, "参数非法，请使用 --help 查看启动选项。\n")


def main(argv: Sequence[str] | None = None, *, assemble: Assembly | None = None) -> int:
    """
    从本机配置启动 Web；显式注入装配用于沿用离线测试边界。

    :return: 正常关闭返回 0；启动失败返回 1；非法参数在读写数据前退出。
    """
    parser = _Parser(
        description="启动本机交易管理", usage="python main.py [--data-dir 目录]", add_help=False, allow_abbrev=False
    )
    parser._optionals.title = "选项"
    parser.add_argument("--help", "-h", action="help", help="显示启动选项并退出")
    parser.add_argument("--data-dir", type=Path, help="指定独立本机数据目录，默认使用本机应用数据目录")
    args = parser.parse_args(argv)
    directory = args.data_dir
    if directory is None:
        directory = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData/Local"))) / "LightweightTrading"
    clock = SystemClock()
    runtime = Runtime(directory, clock=clock, assemble=assemble)
    try:
        config = runtime.start()
        app = create_app(
            runtime.core,
            port=config.port,
            maintenance=runtime,
            deployment={
                **config.view(),
                "data_dir": str(config.directory),
                "workers": 1,
                "schema_revision": str(DATABASE_VERSION),
            },
            static_root=Path(__file__).resolve().parent / "web" / "static",
            presets=FactorPresetStore(config.directory / "factor-presets.json"),
            local_settings=LocalSettingsStore(config.directory),
        )
        server = uvicorn.Server(uvicorn.Config(app, host=config.host, port=config.port, workers=1, access_log=False))
        if current_thread() is main_thread():
            previous = signal.signal(signal.SIGBREAK, signal.default_int_handler)
            try:
                server.run()
            finally:
                signal.signal(signal.SIGBREAK, previous)
        else:
            server.run()
        return 0 if server.started else 1
    except KeyboardInterrupt:
        return 0
    except (ContractViolation, StorageUnavailable) as exc:
        print(str(exc), file=sys.stderr)
    except (OSError, ValueError):
        print("本机目录、配置或 Web 启动失败，请检查权限和端口。", file=sys.stderr)
    finally:
        if not runtime.close(Deadline(clock.monotonic() + 5)):
            print("关闭等待已到期，仍在收尾；完成前保留数据目录锁。", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
