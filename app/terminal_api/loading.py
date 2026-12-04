"""
源码目录插件的唯一导入和契约校验入口，不实例化适配器或连接终端。
"""

import importlib.util
import inspect
import sys
from pathlib import Path
from uuid import uuid4

from .plugin import API_VERSION, ConfigField, ConfigValue, TerminalPlugin


def validate_plugin(plugin: type[TerminalPlugin], identity: str) -> None:
    """
    只检查接口兼容性：实现全部抽象能力、身份与目录名一致、接口主版本匹配；错误不包含配置值。
    方法签名与字段声明错误在首次调用或保存配置时由会话边界转换为受限状态。
    """
    if inspect.isabstract(plugin):
        raise ValueError("须导出实现全部终端能力的 Plugin 类")
    if getattr(plugin, "plugin_id", None) != identity:
        raise ValueError("插件身份须与目录名一致")
    if getattr(plugin, "api_version", None) != API_VERSION:
        raise ValueError("插件接口主版本不兼容")


def _validate_value(field: ConfigField, value: ConfigValue) -> None:
    expected = bool if field.kind == "boolean" else int if field.kind == "integer" else str
    if type(value) is not expected or (field.kind == "choice" and value not in field.choices):
        raise ValueError("配置类型或选项不符")
    if field.required and isinstance(value, str) and not value.strip():
        raise ValueError("必要配置不能为空")


def normalize_config(plugin: type[TerminalPlugin], values: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
    """
    拒绝未知字段，补全声明的默认值，再调用终端专属校验；不修改传入字典。
    """
    fields = {field.key: field for field in plugin.fields}
    if values.keys() - fields.keys():
        raise ValueError("未知配置字段")
    normalized = dict(values)
    for key, field in fields.items():
        if key not in normalized and field.default is not None:
            normalized[key] = field.default
        if key not in normalized:
            if field.required:
                raise ValueError("缺少必要配置")
            continue
        _validate_value(field, normalized[key])
    plugin.validate(dict(normalized))
    return normalized


def load_plugin(directory: Path) -> type[TerminalPlugin]:
    """
    从目录 __init__.py 加载 Plugin 类；独立模块命名支持相对导入并隔离失败。
    """
    module_name = f"_terminal_{directory.name}_{uuid4().hex}"
    spec = importlib.util.spec_from_file_location(module_name, directory / "__init__.py")
    if spec is None or spec.loader is None:
        raise ValueError("插件目录缺少 __init__.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
        plugin = getattr(module, "Plugin", None)
        if not isinstance(plugin, type) or not issubclass(plugin, TerminalPlugin):
            raise TypeError("须导出终端适配类 Plugin")
        validate_plugin(plugin, directory.name)
        return plugin
    except BaseException:
        for name in tuple(sys.modules):
            if name == module_name or name.startswith(module_name + "."):
                del sys.modules[name]
        raise
