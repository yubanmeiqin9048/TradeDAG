"""
插件作者的离线声明检查入口，不创建会话或连接终端。
"""

import argparse
import json
from pathlib import Path

from .loading import load_plugin, normalize_config


def main() -> int:
    """
    检查插件导出与接口声明，可选校验 JSON 配置；失败只输出脱敏原因。
    """
    parser = argparse.ArgumentParser(description="检查终端源码插件契约，不连接或操作终端")
    parser.add_argument("directory", type=Path, help="包含 __init__.py 的插件目录")
    parser.add_argument("--config", type=Path, help="可选的配置值 JSON 文件，不包含 plugin_id 外层")
    args = parser.parse_args()
    try:
        plugin = load_plugin(args.directory.resolve())
        if args.config is not None:
            values = json.loads(args.config.read_text(encoding="utf-8"))
            if not isinstance(values, dict):
                raise ValueError("配置须为对象")
            normalize_config(plugin, values)
    except Exception:  # noqa: BLE001 — 插件异常可能含配置值，只输出固定诊断。
        print("检查失败：请检查 Plugin 导出、目录身份、接口主版本、完整方法及配置声明。")
        return 1
    print(f"检查通过：{plugin.plugin_id} {plugin.version}，接口 {plugin.api_version}；尚未验证真实终端操作。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
