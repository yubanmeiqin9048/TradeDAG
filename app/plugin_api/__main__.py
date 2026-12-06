"""
插件作者离线检查命令行入口：`python -m app.plugin_api check <dir> [--config x.json]`。
"""

import argparse
from pathlib import Path

from .loading import check_plugin
from .sources import SOURCES_API_VERSION, SOURCES_CAPABILITY_ID
from .terminal import TERMINAL_API_VERSION, TERMINAL_CAPABILITY_ID

_KNOWN_CAPABILITIES: dict[str, int] = {
    TERMINAL_CAPABILITY_ID: TERMINAL_API_VERSION,
    SOURCES_CAPABILITY_ID: SOURCES_API_VERSION,
}


def main(argv: list[str] | None = None) -> int:
    """
    离线检查插件导出、目录身份、框架与能力主版本及可选配置，不调用 `start()`。

    :param argv: 可选命令行参数列表；为空时读取进程参数。
    :return: 0 表示检查通过，1 表示检查失败。
    """
    parser = argparse.ArgumentParser(prog="python -m app.plugin_api", description="工作台通用插件离线契约检查工具")
    subparsers = parser.add_subparsers(dest="command", required=True)
    check_parser = subparsers.add_parser("check", help="检查插件目录契约与可选配置文件，不调用 start()")
    check_parser.add_argument("directory", type=Path, help="包含 __init__.py 的插件目录")
    check_parser.add_argument("--config", type=Path, help="可选的 JSON 配置文件路径")
    args = parser.parse_args(argv)
    ok, message = check_plugin(
        args.directory,
        config_path=args.config,
        capability_versions=_KNOWN_CAPABILITIES,
    )
    print(message)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
