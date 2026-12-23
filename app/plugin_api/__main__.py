"""
插件作者离线检查命令行入口：`python -m app.plugin_api check <dir> [--config x.json]`。
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn

from .loading import KNOWN_CAPABILITY_VERSIONS, check_plugin

_CLI_USAGE = "python -m app.plugin_api check <插件目录> [--config <配置文件>]"


class _Parser(argparse.ArgumentParser):
    def format_usage(self) -> str:
        return super().format_usage().replace("usage: ", "用法：", 1)

    def format_help(self) -> str:
        return (
            super()
            .format_help()
            .replace("usage: ", "用法：", 1)
            .replace("\npositional arguments:\n", "\n位置参数：\n")
            .replace("\noptions:\n", "\n选项：\n")
        )

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(2, "参数无效，请使用 --help 查看帮助。\n")


def _build_parser() -> _Parser:
    parser = _Parser(
        prog="python -m app.plugin_api",
        usage=_CLI_USAGE,
        description="工作台通用插件离线契约检查工具",
        add_help=False,
        allow_abbrev=False,
    )
    parser.add_argument("-h", "--help", action="help", help="显示此帮助信息并退出")
    subparsers = parser.add_subparsers(title="子命令", dest="command", required=True, parser_class=_Parser)
    check_parser = subparsers.add_parser(
        "check",
        usage=_CLI_USAGE,
        help="离线检查插件目录契约与可选配置文件，不调用 start()",
        description="离线检查插件目录的 plugin.toml 清单、Plugin 导出、目录身份、版本、能力、配置字段与可选配置文件；不调用 start()，不连接外部服务。",
        add_help=False,
        allow_abbrev=False,
    )
    check_parser.add_argument("-h", "--help", action="help", help="显示此帮助信息并退出")
    check_parser.add_argument(
        "directory", metavar="插件目录", type=Path, help="包含 plugin.toml 与 __init__.py 的插件源码目录"
    )
    check_parser.add_argument("--config", metavar="配置文件", type=Path, help="可选的 JSON 配置文件路径")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """
    离线检查插件导出、目录身份、框架与能力主版本及可选配置，不调用 `start()`。

    :param argv: 可选命令行参数序列；为空时读取进程参数。
    :return: 0 表示检查通过，1 表示检查失败。
    """
    parser = _build_parser()
    args = parser.parse_args(argv)
    ok, message = check_plugin(
        args.directory,
        config_path=args.config,
        capability_versions=KNOWN_CAPABILITY_VERSIONS,
    )
    print(message)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
