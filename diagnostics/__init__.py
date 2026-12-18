"""
宿主共用的结构化日志入口，插件通过 app.plugin_api 使用同一实例。
"""

from ._logger import logger

__all__ = ["logger"]
