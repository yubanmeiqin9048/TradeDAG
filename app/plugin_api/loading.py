"""
源码目录插件的导入、元数据校验、配置归一化与作者离线检查入口。
"""

from __future__ import annotations

import importlib.util
import inspect
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import MappingProxyType
from typing import Any
from uuid import uuid4

from contracts.boundaries import capture_untrusted

from .market import MARKET_API_VERSION, MARKET_CAPABILITY_ID
from .plugin import FRAMEWORK_VERSION, ConfigField, ConfigValue, Plugin
from .sources import SOURCES_API_VERSION, SOURCES_CAPABILITY_ID
from .terminal import TERMINAL_API_VERSION, TERMINAL_CAPABILITY_ID

_VALID_KINDS = frozenset({"text", "path", "integer", "boolean", "choice", "secret"})
KNOWN_CAPABILITY_VERSIONS: Mapping[str, int] = MappingProxyType(
    {
        TERMINAL_CAPABILITY_ID: TERMINAL_API_VERSION,
        SOURCES_CAPABILITY_ID: SOURCES_API_VERSION,
        MARKET_CAPABILITY_ID: MARKET_API_VERSION,
    }
)
_LOAD_DIAGNOSTICS: Mapping[str, str] = MappingProxyType(
    {
        "插件目录缺少 __init__.py": "检查失败：插件目录缺少 __init__.py。",
        "无法解析插件入口模块": "检查失败：无法解析插件入口模块。",
        "导入插件模块失败": "检查失败：导入插件模块失败。",
        "须导出继承自 Plugin 的类": "检查失败：须在 __init__.py 中导出继承自 Plugin 的类。",
        "须导出实现全部抽象方法的 Plugin 类": "检查失败：须导出实现全部抽象方法的 Plugin 类。",
        "插件身份须与目录名一致": "检查失败：插件 plugin_id 须与目录名一致。",
        "插件名称不能为空": "检查失败：插件名称不能为空。",
        "插件版本不能为空": "检查失败：插件版本不能为空。",
        "插件框架主版本须为正整数": "检查失败：插件框架主版本须为正整数。",
        "插件须声明至少一项能力及接口主版本": "检查失败：插件须声明至少一项能力及接口主版本。",
        "插件能力声明格式无效": "检查失败：插件能力声明格式无效。",
        "插件依赖声明须为非空字符串序列": "检查失败：插件依赖声明须为非空字符串序列。",
        "读取插件配置字段声明失败": "检查失败：读取插件配置字段声明失败。",
        "配置字段声明须为序列": "检查失败：插件配置字段声明无效。",
        "配置字段项须为 ConfigField": "检查失败：插件配置字段声明无效。",
        "配置字段键名无效或重复": "检查失败：插件配置字段声明无效。",
        "配置字段显示名称不能为空": "检查失败：插件配置字段声明无效。",
        "配置字段说明须为字符串": "检查失败：插件配置字段声明无效。",
        "配置字段 required 须为布尔值": "检查失败：插件配置字段声明无效。",
        "配置字段类型不受支持": "检查失败：插件配置字段声明无效。",
        "choice 字段须提供非空且不重复的元组选项": "检查失败：插件配置字段声明无效。",
        "非 choice 字段不能声明 choices": "检查失败：插件配置字段声明无效。",
        "secret 字段不能声明默认值": "检查失败：插件配置字段声明无效。",
        "配置字段默认值与声明不符": "检查失败：插件配置字段声明无效。",
    }
)
_CONFIG_DIAGNOSTICS: Mapping[str, str] = MappingProxyType(
    {
        "配置须为键值映射": "检查失败：配置文件须为 JSON 对象。",
        "存在未知配置字段": "检查失败：配置文件包含未声明的配置字段。",
        "缺少必要配置": "检查失败：配置文件缺少必要配置项。",
        "配置值类型不符": "检查失败：配置项值类型与字段声明不符。",
        "配置选项不在声明范围内": "检查失败：配置项取值不在声明选项范围内。",
        "必要配置不能为空": "检查失败：必要配置项不能为空。",
        "插件专属配置校验未通过": "检查失败：配置未通过插件专属校验。",
        "插件校验返回值须为字典": "检查失败：插件配置校验返回值格式无效。",
        "插件校验返回了未声明的配置字段": "检查失败：插件配置校验返回了未声明的字段。",
        "插件校验结果缺少必要配置": "检查失败：插件配置校验结果缺少必要配置项。",
    }
)


class PluginLoadError(ValueError):
    """
    插件导入失败、导出不合规、目录身份不一致或字段声明无效。
    """


class PluginIncompatibleError(ValueError):
    """
    插件声明的框架主版本与宿主不兼容。
    """


class PluginConfigError(ValueError):
    """
    插件配置不符合字段声明或插件专属校验。
    """


def _validate_value_type(field: ConfigField, value: Any) -> None:
    if field.kind == "boolean":
        valid = type(value) is bool
    elif field.kind == "integer":
        valid = type(value) is int
    else:
        valid = type(value) is str
    if not valid:
        raise PluginConfigError("配置值类型不符")
    if field.kind == "choice" and value not in field.choices:
        raise PluginConfigError("配置选项不在声明范围内")
    if field.required and isinstance(value, str) and not value.strip():
        raise PluginConfigError("必要配置不能为空")


def validate_config_fields(fields: Sequence[ConfigField]) -> tuple[ConfigField, ...]:
    """
    检查插件配置字段的键名是否唯一、类型是否合法、默认值是否与类型匹配。

    :param fields: 插件类返回的字段序列。
    :return: 校验通过的字段元组。
    :raises PluginLoadError: 字段序列结构、键名、类型、选项或默认值不合法时抛出。
    """
    if isinstance(fields, (str, bytes)) or not isinstance(fields, Sequence):
        raise PluginLoadError("配置字段声明须为序列")
    seen: set[str] = set()
    validated: list[ConfigField] = []
    for item in fields:
        if not isinstance(item, ConfigField):
            raise PluginLoadError("配置字段项须为 ConfigField")
        if not isinstance(item.key, str) or not item.key.strip() or item.key in seen:
            raise PluginLoadError("配置字段键名无效或重复")
        if not isinstance(item.label, str) or not item.label.strip():
            raise PluginLoadError("配置字段显示名称不能为空")
        if not isinstance(item.description, str):
            raise PluginLoadError("配置字段说明须为字符串")
        if type(item.required) is not bool:
            raise PluginLoadError("配置字段 required 须为布尔值")
        if item.kind not in _VALID_KINDS:
            raise PluginLoadError("配置字段类型不受支持")
        if item.kind == "choice":
            if (
                not isinstance(item.choices, tuple)
                or not item.choices
                or any(not isinstance(choice, str) or not choice.strip() for choice in item.choices)
                or len(set(item.choices)) != len(item.choices)
            ):
                raise PluginLoadError("choice 字段须提供非空且不重复的元组选项")
        elif item.choices:
            raise PluginLoadError("非 choice 字段不能声明 choices")
        if item.kind == "secret" and item.default is not None:
            raise PluginLoadError("secret 字段不能声明默认值")
        if item.default is not None:
            try:
                _validate_value_type(item, item.default)
            except PluginConfigError as exc:
                raise PluginLoadError("配置字段默认值与声明不符") from exc
        seen.add(item.key)
        validated.append(item)
    return tuple(validated)


def validate_plugin_metadata(plugin: type[Plugin], identity: str) -> None:
    """
    校验插件类的导出身份与类属性形状，不在此处拒绝框架主版本不兼容的插件。

    :param plugin: 待检查的插件类。
    :param identity: 期望的插件目录身份。
    :raises PluginLoadError: 类为抽象、身份与目录名不一致或元数据属性不合法时抛出。
    """
    if inspect.isabstract(plugin):
        raise PluginLoadError("须导出实现全部抽象方法的 Plugin 类")
    for method_name in ("config_fields", "validate_config", "start", "capability", "close"):
        if not callable(getattr(plugin, method_name, None)):
            raise PluginLoadError("须导出实现全部抽象方法的 Plugin 类")
    plugin_id = getattr(plugin, "plugin_id", None)
    if not isinstance(plugin_id, str) or not plugin_id.strip() or plugin_id != identity:
        raise PluginLoadError("插件身份须与目录名一致")
    name = getattr(plugin, "name", None)
    if not isinstance(name, str) or not name.strip():
        raise PluginLoadError("插件名称不能为空")
    version = getattr(plugin, "version", None)
    if not isinstance(version, str) or not version.strip():
        raise PluginLoadError("插件版本不能为空")
    framework_version = getattr(plugin, "framework_version", None)
    if not isinstance(framework_version, int) or isinstance(framework_version, bool) or framework_version <= 0:
        raise PluginLoadError("插件框架主版本须为正整数")
    capabilities = getattr(plugin, "capabilities", None)
    if not isinstance(capabilities, Mapping) or not capabilities:
        raise PluginLoadError("插件须声明至少一项能力及接口主版本")
    for cap_id, cap_version in capabilities.items():
        if (
            not isinstance(cap_id, str)
            or not cap_id.strip()
            or not isinstance(cap_version, int)
            or isinstance(cap_version, bool)
            or cap_version <= 0
        ):
            raise PluginLoadError("插件能力声明格式无效")
    dependencies = getattr(plugin, "dependencies", ())
    if (
        isinstance(dependencies, (str, bytes))
        or not isinstance(dependencies, Sequence)
        or any(not isinstance(dep, str) or not dep.strip() for dep in dependencies)
    ):
        raise PluginLoadError("插件依赖声明须为非空字符串序列")


def validate_plugin(plugin: type[Plugin], identity: str) -> None:
    """
    检查插件类元数据、框架主版本与配置字段声明；错误不回显配置值。

    :param plugin: 待校验的插件类。
    :param identity: 期望的插件目录身份。
    :raises PluginLoadError: 导出结构、身份或字段声明无效时抛出。
    :raises PluginIncompatibleError: 框架主版本与当前宿主不兼容时抛出。
    """
    validate_plugin_metadata(plugin, identity)
    if plugin.framework_version != FRAMEWORK_VERSION:
        raise PluginIncompatibleError("插件框架主版本不兼容")
    try:
        raw_fields = plugin.config_fields()
    except (Exception, SystemExit) as exc:
        raise PluginLoadError("读取插件配置字段声明失败") from exc
    validate_config_fields(raw_fields)


def normalize_config(plugin: type[Plugin], values: Mapping[str, Any]) -> dict[str, ConfigValue]:
    """
    按插件字段声明检查未知键、补全默认值、校验类型与必填，再调用插件专属校验。

    不修改传入字典，也不连接外部系统。

    :param plugin: 已通过框架版本校验的插件类。
    :param values: 待校验的配置值映射。
    :return: 经宿主与插件共同归一化后的配置字典。
    :raises PluginLoadError: 插件自身的字段声明无效时抛出。
    :raises PluginConfigError: 配置存在未知字段、缺必填项、类型错误或插件专属校验不通过时抛出。
    """
    if not isinstance(values, Mapping):
        raise PluginConfigError("配置须为键值映射")
    try:
        raw_fields = plugin.config_fields()
    except (Exception, SystemExit) as exc:
        raise PluginLoadError("读取插件配置字段声明失败") from exc
    fields = validate_config_fields(raw_fields)
    field_map = {field.key: field for field in fields}
    if set(values.keys()) - set(field_map.keys()):
        raise PluginConfigError("存在未知配置字段")
    prepared: dict[str, ConfigValue] = {}
    for key, field in field_map.items():
        if key in values:
            raw = values[key]
            _validate_value_type(field, raw)
            prepared[key] = raw
        elif field.default is not None:
            prepared[key] = field.default
        elif field.required:
            raise PluginConfigError("缺少必要配置")
    try:
        normalized = plugin.validate_config(dict(prepared))
    except (Exception, SystemExit) as exc:
        raise PluginConfigError("插件专属配置校验未通过") from exc
    if not isinstance(normalized, dict):
        raise PluginConfigError("插件校验返回值须为字典")
    if set(normalized.keys()) - set(field_map.keys()):
        raise PluginConfigError("插件校验返回了未声明的配置字段")
    result: dict[str, ConfigValue] = {}
    for key, field in field_map.items():
        if key not in normalized:
            if field.required:
                raise PluginConfigError("插件校验结果缺少必要配置")
            continue
        value = normalized[key]
        _validate_value_type(field, value)
        result[key] = value
    return result


def _cleanup_modules(prefix: str) -> None:
    for name in tuple(sys.modules):
        if name == prefix or name.startswith(prefix + "."):
            del sys.modules[name]


def load_plugin_class(directory: Path) -> type[Plugin]:
    """
    从源码目录 `__init__.py` 导入 `Plugin` 类并检查元数据，不拒绝框架版本不兼容。

    独立模块命名支持插件内部相对导入，导入或校验失败时自动清理 `sys.modules`。

    :param directory: 插件目录路径。
    :return: 导入成功的插件类。
    :raises PluginLoadError: 目录缺少入口、导入失败、未导出合规类或身份不符时抛出。
    """
    init_file = directory / "__init__.py"
    if not init_file.is_file():
        raise PluginLoadError("插件目录缺少 __init__.py")
    module_name = f"_plugin_{directory.name}_{uuid4().hex}"
    spec = importlib.util.spec_from_file_location(module_name, init_file)
    if spec is None or spec.loader is None:
        raise PluginLoadError("无法解析插件入口模块")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        try:
            spec.loader.exec_module(module)
        except (Exception, SystemExit) as exc:
            raise PluginLoadError("导入插件模块失败") from exc
        plugin = getattr(module, "Plugin", None)
        if not isinstance(plugin, type) or not issubclass(plugin, Plugin):
            raise PluginLoadError("须导出继承自 Plugin 的类")
        validate_plugin_metadata(plugin, directory.name)
        return plugin
    except PluginLoadError:
        _cleanup_modules(module_name)
        raise
    except BaseException as exc:
        _cleanup_modules(module_name)
        if isinstance(exc, (Exception, SystemExit)):
            raise PluginLoadError("导入插件模块失败") from exc
        raise


def load_plugin(directory: Path) -> type[Plugin]:
    """
    导入插件类并校验框架主版本与配置字段声明，不实例化插件也不调用 `start()`。

    :param directory: 插件目录路径。
    :return: 兼容当前框架的插件类。
    :raises PluginLoadError: 导入失败、导出不合规或字段声明无效时抛出。
    :raises PluginIncompatibleError: 框架主版本不兼容时抛出。
    """
    plugin = load_plugin_class(directory)
    try:
        validate_plugin(plugin, directory.name)
    except BaseException:
        module_prefix = plugin.__module__.split(".")[0]
        if module_prefix.startswith("_plugin_"):
            _cleanup_modules(module_prefix)
        raise
    return plugin


def check_plugin(
    directory: Path,
    *,
    config_path: Path | None = None,
    capability_versions: Mapping[str, int] | None = None,
) -> tuple[bool, str]:
    """
    离线检查源码插件目录的契约声明与可选配置，不构造实例也不调用 `start()`。

    所有失败返回固定脱敏诊断，不输出配置值或底层异常细节。

    :param directory: 插件目录路径。
    :param config_path: 可选的 JSON 配置文件路径。
    :param capability_versions: 可选的宿主已注册能力主版本映射；为空时默认使用 `KNOWN_CAPABILITY_VERSIONS`。
    :return: `(是否通过, 脱敏后的中文结果说明)`。
    """
    try:
        resolved = directory.resolve()
        is_dir = resolved.is_dir()
    except OSError:
        return False, "检查失败：插件目录不存在或无法访问。"
    if not is_dir:
        return False, "检查失败：插件目录不存在或不是有效目录。"
    if not (resolved / "__init__.py").is_file():
        return False, "检查失败：插件目录缺少 __init__.py。"

    plugin: type[Plugin] | None = None
    try:
        loaded = capture_untrusted(lambda: load_plugin(resolved))
        if loaded.failure is not None:
            failure = loaded.failure
            if isinstance(failure, PluginIncompatibleError):
                return False, "检查失败：插件框架主版本与当前宿主不兼容。"
            if isinstance(failure, PluginLoadError):
                return False, _LOAD_DIAGNOSTICS.get(
                    str(failure), "检查失败：请检查 Plugin 导出、目录身份、能力声明与配置字段定义。"
                )
            return False, "检查失败：请检查 Plugin 导出、目录身份、能力声明与配置字段定义。"
        plugin = loaded.value
        assert plugin is not None

        expected_capabilities = KNOWN_CAPABILITY_VERSIONS if capability_versions is None else capability_versions
        declared_outcome = capture_untrusted(lambda: dict(plugin.capabilities))
        if declared_outcome.failure is not None:
            return False, "检查失败：插件能力声明格式无效。"
        declared = declared_outcome.value
        assert declared is not None
        if any(cap_id not in expected_capabilities for cap_id in declared):
            return False, "检查失败：存在宿主未注册的能力声明。"
        if any(expected_capabilities[cap_id] != cap_ver for cap_id, cap_ver in declared.items()):
            return False, "检查失败：存在接口主版本不兼容的能力声明。"

        if config_path is not None:
            try:
                raw_text = config_path.read_text(encoding="utf-8")
            except OSError, UnicodeDecodeError:
                return False, "检查失败：无法读取配置文件。"
            try:
                values = json.loads(raw_text)
            except json.JSONDecodeError, ValueError:
                return False, "检查失败：配置文件不是有效的 JSON。"
            if not isinstance(values, dict):
                return False, "检查失败：配置文件须为 JSON 对象。"
            normalized = capture_untrusted(lambda: normalize_config(plugin, values))
            if normalized.failure is not None:
                failure = normalized.failure
                if isinstance(failure, PluginLoadError):
                    return False, _LOAD_DIAGNOSTICS.get(str(failure), "检查失败：插件配置字段声明无效。")
                if isinstance(failure, PluginConfigError):
                    return False, _CONFIG_DIAGNOSTICS.get(str(failure), "检查失败：配置文件未通过插件配置校验。")
                return False, "检查失败：配置文件未通过插件配置校验。"

        caps_summary = ", ".join(f"{cap_id}:v{ver}" for cap_id, ver in sorted(declared.items()))
        config_note = "，配置校验通过" if config_path is not None else ""
        summary = (
            f"检查通过：{plugin.plugin_id}（{plugin.name.strip()}）{plugin.version.strip()}，"
            f"框架 v{plugin.framework_version}，能力 {caps_summary}{config_note}；"
            "未调用 start()，尚未验证真实外部操作。"
        )
        return True, summary
    finally:
        if plugin is not None:
            module_prefix = plugin.__module__.split(".")[0]
            if module_prefix.startswith("_plugin_"):
                _cleanup_modules(module_prefix)
