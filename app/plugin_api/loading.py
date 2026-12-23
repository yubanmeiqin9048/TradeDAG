"""
框架 v2 插件清单与类导入、配置归一化及作者离线检查入口。
"""

from __future__ import annotations

import importlib.abc
import importlib.machinery
import importlib.util
import inspect
import json
import sys
from collections.abc import Buffer, Mapping, Sequence
from pathlib import Path
from threading import Lock
from types import MappingProxyType
from typing import Any
from uuid import uuid4

from contracts.boundaries import capture_untrusted

from .manifest import (
    PLUGIN_MANIFEST_NAME,
    PluginDescriptor,
    PluginIncompatibleError,
    PluginLoadError,
    PluginManifest,
    load_plugin_manifest,
    parse_plugin_manifest,
    validate_manifest,
)
from .market import MARKET_API_VERSION, MARKET_CAPABILITY_ID
from .plugin import ConfigField, ConfigValue, Plugin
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
        "插件目录缺少 plugin.toml，框架 v2 仅支持通过 plugin.toml 声明插件元数据": (
            "检查失败：插件目录缺少 plugin.toml，框架 v2 仅支持通过 plugin.toml 声明插件元数据。"
        ),
        "无法读取 plugin.toml": "检查失败：无法读取 plugin.toml。",
        "plugin.toml 不是有效的 TOML 文件": "检查失败：plugin.toml 不是有效的 TOML 文件。",
        "plugin.toml 顶层结构无效": "检查失败：plugin.toml 顶层结构无效。",
        "plugin.toml 包含未定义的字段": "检查失败：plugin.toml 包含未定义的字段。",
        "plugin.toml 缺少必填字段": "检查失败：plugin.toml 缺少必填字段。",
        "插件目录缺少 __init__.py": "检查失败：插件目录缺少 __init__.py。",
        "无法解析插件入口模块": "检查失败：无法解析插件入口模块。",
        "导入插件模块失败": "检查失败：导入插件模块失败。",
        "须导出继承自 Plugin 的类": "检查失败：须在 __init__.py 中导出继承自 Plugin 的类。",
        "须导出实现全部抽象方法的 Plugin 类": "检查失败：须导出实现全部抽象方法的 Plugin 类。",
        "插件身份格式无效": "检查失败：插件 plugin_id 格式无效。",
        "插件身份须与目录名一致": "检查失败：插件 plugin_id 须与目录名一致。",
        "插件名称不能为空": "检查失败：插件名称不能为空。",
        "插件版本须为有效的语义化版本号": "检查失败：插件版本须为有效的语义化版本号。",
        "插件框架主版本须为正整数": "检查失败：插件框架主版本须为正整数。",
        "插件 Python 版本要求格式无效": "检查失败：插件 requires_python 格式无效。",
        "插件须声明至少一项能力及接口主版本": "检查失败：插件须声明至少一项能力及接口主版本。",
        "插件能力声明格式无效": "检查失败：插件能力声明格式无效。",
        "插件依赖声明须为有效的 PEP 508 字符串序列": "检查失败：插件 dependencies 须为有效的 PEP 508 字符串序列。",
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
_INCOMPATIBLE_DIAGNOSTICS: Mapping[str, str] = MappingProxyType(
    {
        "插件框架主版本不兼容": "检查失败：插件框架主版本与当前宿主不兼容。",
        "插件要求的 Python 版本与当前运行环境不兼容": "检查失败：插件要求的 Python 版本与当前运行环境不兼容。",
        "存在宿主未注册的能力声明": "检查失败：存在宿主未注册的能力声明。",
        "存在接口主版本不兼容的能力声明": "检查失败：存在接口主版本不兼容的能力声明。",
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


def validate_plugin(plugin: type[Plugin]) -> None:
    """
    检查插件类导出形态与配置字段声明；静态元数据统一由 `plugin.toml` 提供。

    :param plugin: 待校验的插件类。
    :raises PluginLoadError: 类为抽象、缺少必要方法或配置字段声明无效时抛出。
    """
    if inspect.isabstract(plugin):
        raise PluginLoadError("须导出实现全部抽象方法的 Plugin 类")
    for method_name in ("config_fields", "validate_config", "start", "capability", "close"):
        if not callable(getattr(plugin, method_name, None)):
            raise PluginLoadError("须导出实现全部抽象方法的 Plugin 类")
    try:
        raw_fields = plugin.config_fields()
    except (Exception, SystemExit) as exc:
        raise PluginLoadError("读取插件配置字段声明失败") from exc
    validate_config_fields(raw_fields)


def normalize_config(plugin: type[Plugin], values: Mapping[str, Any]) -> dict[str, ConfigValue]:
    """
    按插件字段声明检查未知键、补全默认值、校验类型与必填，再调用插件专属校验。

    不修改传入字典，也不连接外部系统。

    :param plugin: 已通过清单与类校验的插件类。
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


_FRESH_LOCK = Lock()
_FRESH_PREFIXES: dict[str, Path] = {}
_FRESH_FINDER_INSTALLED = False


class _FreshSourceLoader(importlib.machinery.SourceFileLoader):
    def get_code(self, fullname: str) -> Any:
        source_path = self.get_filename(fullname)
        source_bytes = self.get_data(source_path)
        return self.source_to_code(source_bytes, source_path)

    def set_data(self, path: str, data: Buffer, *, _mode: int = 0o666) -> None:
        return None


class _FreshPackageFinder(importlib.abc.MetaPathFinder):
    def find_spec(
        self,
        fullname: str,
        path: Sequence[str] | None,
        target: Any = None,
    ) -> importlib.machinery.ModuleSpec | None:
        if not fullname.startswith("_plugin_"):
            return None
        prefix = fullname.split(".", 1)[0]
        with _FRESH_LOCK:
            root = _FRESH_PREFIXES.get(prefix)
        if root is None:
            return None
        parts = fullname.split(".")[1:]
        if not parts:
            init_file = root / "__init__.py"
            if init_file.is_file():
                return importlib.util.spec_from_file_location(
                    fullname,
                    init_file,
                    loader=_FreshSourceLoader(fullname, str(init_file)),
                    submodule_search_locations=[str(root)],
                )
            return None
        rel = Path(*parts)
        pkg_init = root / rel / "__init__.py"
        if pkg_init.is_file():
            return importlib.util.spec_from_file_location(
                fullname,
                pkg_init,
                loader=_FreshSourceLoader(fullname, str(pkg_init)),
                submodule_search_locations=[str(pkg_init.parent)],
            )
        mod_file = root / rel.with_suffix(".py")
        if mod_file.is_file():
            return importlib.util.spec_from_file_location(
                fullname,
                mod_file,
                loader=_FreshSourceLoader(fullname, str(mod_file)),
            )
        return None


def _register_fresh_prefix(prefix: str, directory: Path) -> None:
    global _FRESH_FINDER_INSTALLED
    with _FRESH_LOCK:
        _FRESH_PREFIXES[prefix] = directory.resolve()
        if not _FRESH_FINDER_INSTALLED:
            sys.meta_path.insert(0, _FreshPackageFinder())
            _FRESH_FINDER_INSTALLED = True


def cleanup_plugin_modules(prefix: str) -> None:
    """
    清理以指定临时模块前缀注册在 `sys.modules` 中的插件模块及子模块。

    :param prefix: 临时插件包模块名前缀。
    """
    with _FRESH_LOCK:
        _FRESH_PREFIXES.pop(prefix, None)
    for name in tuple(sys.modules):
        if name == prefix or name.startswith(prefix + "."):
            del sys.modules[name]


def _import_plugin_class(directory: Path, plugin_id: str, *, fresh_source: bool = False) -> type[Plugin]:
    init_file = directory / "__init__.py"
    if not init_file.is_file():
        raise PluginLoadError("插件目录缺少 __init__.py")
    module_name = f"_plugin_{plugin_id}_{uuid4().hex}"
    if fresh_source:
        _register_fresh_prefix(module_name, directory)
        spec = importlib.util.spec_from_file_location(
            module_name,
            init_file,
            loader=_FreshSourceLoader(module_name, str(init_file)),
            submodule_search_locations=[str(directory.resolve())],
        )
    else:
        spec = importlib.util.spec_from_file_location(module_name, init_file)
    if spec is None or spec.loader is None:
        cleanup_plugin_modules(module_name)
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
        validate_plugin(plugin)
        return plugin
    except PluginLoadError:
        cleanup_plugin_modules(module_name)
        raise
    except BaseException as exc:
        cleanup_plugin_modules(module_name)
        if isinstance(exc, (Exception, SystemExit)):
            raise PluginLoadError("导入插件模块失败") from exc
        raise


def load_plugin_descriptor(
    directory: Path,
    *,
    capability_versions: Mapping[str, int] | None = None,
    python_version: tuple[int, int, int] | None = None,
    fresh_source: bool = False,
    require_matching_dir_name: bool = True,
) -> PluginDescriptor:
    """
    先读取并校验 `plugin.toml`，兼容通过后再导入 `__init__.py` 导出的 `Plugin` 类；不调用 `start()`。

    :param directory: 插件源码目录路径。
    :param capability_versions: 可选宿主已注册能力接口主版本映射；为空时不在加载阶段逐项拒绝能力。
    :param python_version: 可选运行环境 Python `(major, minor, micro)`。
    :param fresh_source: 为 True 时绕过 `.pyc` 字节码缓存并直接从源码编译导入。
    :param require_matching_dir_name: 为真时要求 `plugin_id` 与目录名完全一致。
    :return: 通过校验的插件描述符。
    :raises PluginLoadError: 清单缺失/无效、入口导入失败或类导出不合规时抛出。
    :raises PluginIncompatibleError: 框架主版本、Python 版本或能力接口主版本不兼容时抛出。
    """
    manifest = load_plugin_manifest(directory, require_matching_dir_name=require_matching_dir_name)
    validate_manifest(
        manifest,
        expected_plugin_id=directory.name if require_matching_dir_name else None,
        capability_versions=capability_versions,
        python_version=python_version,
    )
    plugin_cls = _import_plugin_class(directory, manifest.plugin_id, fresh_source=fresh_source)
    return PluginDescriptor(manifest=manifest, plugin_class=plugin_cls)


def load_plugin(directory: Path) -> PluginDescriptor:
    """
    加载并校验插件描述符，不实例化插件也不调用 `start()`。

    :param directory: 插件源码目录路径。
    :return: 兼容当前框架的插件描述符。
    :raises PluginLoadError: 清单或导出不合规时抛出。
    :raises PluginIncompatibleError: 框架主版本或 Python 版本不兼容时抛出。
    """
    return load_plugin_descriptor(directory)


def format_plugin_failure(failure: BaseException) -> str:
    """
    将插件清单、兼容性或配置异常转换为固定脱敏中文说明。

    :param failure: 插件校验或加载阶段捕获的异常。
    :return: 脱敏后的中文诊断文案。
    """
    if isinstance(failure, PluginIncompatibleError):
        return _INCOMPATIBLE_DIAGNOSTICS.get(str(failure), "检查失败：插件与当前宿主环境不兼容。")
    if isinstance(failure, PluginLoadError):
        return _LOAD_DIAGNOSTICS.get(
            str(failure), "检查失败：请检查 plugin.toml 清单、Plugin 导出、目录身份、能力声明与配置字段定义。"
        )
    if isinstance(failure, PluginConfigError):
        return _CONFIG_DIAGNOSTICS.get(str(failure), "检查失败：配置文件未通过插件配置校验。")
    return "检查失败：请检查 plugin.toml 清单、Plugin 导出、目录身份、能力声明与配置字段定义。"


def check_plugin(
    directory: Path,
    *,
    config_path: Path | None = None,
    capability_versions: Mapping[str, int] | None = None,
    python_version: tuple[int, int, int] | None = None,
) -> tuple[bool, str]:
    """
    离线检查插件目录的 `plugin.toml` 清单、导出类及可选配置，不构造实例也不调用 `start()`。

    所有失败返回固定脱敏诊断，不输出配置值或底层异常细节。

    :param directory: 插件目录路径。
    :param config_path: 可选的 JSON 配置文件路径。
    :param capability_versions: 可选的宿主已注册能力主版本映射；为空时默认使用 `KNOWN_CAPABILITY_VERSIONS`。
    :param python_version: 可选运行环境 Python `(major, minor, micro)`。
    :return: `(是否通过, 脱敏后的中文结果说明)`。
    """
    try:
        resolved = directory.resolve()
        is_dir = resolved.is_dir()
    except OSError:
        return False, "检查失败：插件目录不存在或无法访问。"
    if not is_dir:
        return False, "检查失败：插件目录不存在或不是有效目录。"
    if not (resolved / PLUGIN_MANIFEST_NAME).is_file():
        return False, _LOAD_DIAGNOSTICS["插件目录缺少 plugin.toml，框架 v2 仅支持通过 plugin.toml 声明插件元数据"]

    expected_capabilities = KNOWN_CAPABILITY_VERSIONS if capability_versions is None else capability_versions
    descriptor: PluginDescriptor | None = None
    try:
        loaded = capture_untrusted(
            lambda: load_plugin_descriptor(
                resolved,
                capability_versions=expected_capabilities,
                python_version=python_version,
            )
        )
        if loaded.failure is not None:
            return False, format_plugin_failure(loaded.failure)
        descriptor = loaded.value
        assert descriptor is not None
        manifest = descriptor.manifest
        plugin = descriptor.plugin_class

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
                return False, format_plugin_failure(normalized.failure)

        caps_summary = ", ".join(f"{cap_id}:v{ver}" for cap_id, ver in sorted(manifest.capabilities.items()))
        config_note = "，配置校验通过" if config_path is not None else ""
        summary = (
            f"检查通过：{manifest.plugin_id}（{manifest.name}）{manifest.version}，"
            f"框架 v{manifest.framework_version}，Python {manifest.requires_python}，"
            f"能力 {caps_summary}{config_note}；未调用 start()，尚未验证真实外部操作。"
        )
        return True, summary
    finally:
        if descriptor is not None:
            module_prefix = descriptor.plugin_class.__module__.split(".")[0]
            if module_prefix.startswith("_plugin_"):
                cleanup_plugin_modules(module_prefix)


__all__ = [
    "KNOWN_CAPABILITY_VERSIONS",
    "PLUGIN_MANIFEST_NAME",
    "PluginConfigError",
    "PluginDescriptor",
    "PluginIncompatibleError",
    "PluginLoadError",
    "PluginManifest",
    "check_plugin",
    "cleanup_plugin_modules",
    "format_plugin_failure",
    "load_plugin",
    "load_plugin_descriptor",
    "load_plugin_manifest",
    "normalize_config",
    "parse_plugin_manifest",
    "validate_config_fields",
    "validate_manifest",
    "validate_plugin",
]
