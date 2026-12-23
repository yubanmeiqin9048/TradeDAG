"""
源码入口：在运行生命周期前应用待重启插件依赖更新，恢复核心、开放本机 Web 并在退出后交接重启。
"""

import argparse
import os
import signal
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from socket import socket
from sqlite3 import Error as SQLiteError
from typing import NoReturn

RESTART_EXIT_CODE = 75


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(2, "参数非法，请使用 --help 查看启动选项。\n")


def apply_pending_plugin_upgrades(store_root: Path) -> tuple[str, ...]:
    """
    在导入任何插件运行代码前应用待重启的共享依赖替换与暂存插件包。
    """
    from app.plugin_deps import DependencyManager
    from app.plugin_store import PluginStore

    store = PluginStore(store_root)
    store.recover_interrupted()
    return store.apply_pending_upgrades(DependencyManager())


def _spawn_self(argv: Sequence[str]) -> None:
    command = [sys.executable, "-X", "utf8", str(Path(__file__).resolve()), *argv]
    if sys.platform == "win32":
        subprocess.Popen(command, close_fds=True)
        return
    os.execv(sys.executable, command)


def main(argv: Sequence[str] | None = None) -> int:
    """
    只启动新格式工作台；退出 HTTP、后台任务并释放数据锁后再交接重启。
    """
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    parser = _Parser(description="启动 TradeDAG 本机交易工作台", allow_abbrev=False)
    parser.add_argument("--data-dir", type=Path, help="新格式本机数据目录，默认使用用户目录下的 .config/tradedag")
    parser.add_argument("--port", type=int, default=8765, help="本机回环监听端口，默认 8765")
    args = parser.parse_args(raw_argv)
    if not 1 <= args.port <= 65535:
        parser.error("端口不合法")

    default_store_root = Path(__file__).resolve().parent / "plugins"
    try:
        if apply_pending_plugin_upgrades(default_store_root):
            if os.environ.get("TRADEDAG_LAUNCHER") == "1":
                return RESTART_EXIT_CODE
            _spawn_self(raw_argv)
            return 0
    except OSError, ValueError:
        print("应用待重启插件更新失败，已继续尝试以原有版本启动。", file=sys.stderr)

    import uvicorn

    from app.events import ChangeFeed
    from app.host import open_workbench
    from contracts.errors import StorageUnavailable
    from storage.database import FormatError

    feed = ChangeFeed()
    restart_requested = False

    class _Server(uvicorn.Server):
        async def shutdown(self, sockets: list[socket] | None = None) -> None:
            feed.close()
            await super().shutdown(sockets)

    directory = args.data_dir or Path.home() / ".config" / "tradedag"
    try:
        server_holder: list[_Server] = []

        def request_restart() -> None:
            nonlocal restart_requested
            restart_requested = True
            if server_holder:
                server_holder[0].should_exit = True

        with open_workbench(
            directory,
            port=args.port,
            change_feed=feed,
            on_restart_requested=request_restart,
            auto_check_updates=True,
        ) as app:
            server = _Server(
                uvicorn.Config(app, host="127.0.0.1", port=args.port, workers=1, proxy_headers=False, access_log=False)
            )
            server_holder.append(server)

            def stop(signum: int, frame: object) -> None:
                server.should_exit = True

            stop_signal = signal.SIGBREAK if sys.platform == "win32" else signal.SIGTERM
            previous = signal.signal(stop_signal, stop)
            try:
                server.run()
            finally:
                signal.signal(stop_signal, previous)
            exit_code = 0 if server.started else 1
    except KeyboardInterrupt:
        return 0
    except (StorageUnavailable, FormatError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except PermissionError:
        print(f"无法写入工作台数据目录 {directory}，请检查目录和启动进程的写入权限。", file=sys.stderr)
        return 1
    except OSError, SQLiteError, ValueError:
        print("工作台启动失败，请核对目录、配对配置及端口。", file=sys.stderr)
        return 1

    if restart_requested:
        if os.environ.get("TRADEDAG_LAUNCHER") == "1":
            return RESTART_EXIT_CODE
        _spawn_self(raw_argv)
        return 0
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
