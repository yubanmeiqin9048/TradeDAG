"""
框架 v3 标准 Python 包插件清单与类导入、配置归一化及作者离线检查入口。
"""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.machinery
import importlib.metadata
import importlib.util
import inspect
import json
import sys
from collections.abc import Buffer, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from types import MappingProxyType, TracebackType
from typing import Any, Self
from uuid import uuid4

from .advice import ADVICE_API_VERSION, ADVICE_CAPABILITY_ID, AdviceCapability
from .manifest import (
    PLUGIN_ENTRY_POINT_GROUP,
    PLUGIN_MANIFEST_NAME,
    DirectUrlInfo,
    PluginDescriptor,
    PluginIncompatibleError,
    PluginLoadError,
    PluginManifest,
    PluginSourceKind,
    canonicalize_package_name,
    compare_version_strings,
    load_distribution_manifest,
    load_plugin_manifest,
    parse_plugin_manifest,
    parse_pyproject_text,
    read_direct_url,
    validate_manifest,
)
from .market import MARKET_API_VERSION, MARKET_CAPABILITY_ID, MarketCapability
from .plugin import ConfigField, ConfigValue, Plugin
from .sources import SOURCES_API_VERSION, SOURCES_CAPABILITY_ID, SourcesCapability
from .terminal import TERMINAL_API_VERSION, TERMINAL_CAPABILITY_ID

_VALID_KINDS = frozenset({"text", "path", "integer", "boolean", "choice", "secret"})
KNOWN_CAPABILITY_VERSIONS: Mapping[str, int] = MappingProxyType(
    {
        TERMINAL_CAPABILITY_ID: TERMINAL_API_VERSION,
        SOURCES_CAPABILITY_ID: SOURCES_API_VERSION,
        MARKET_CAPABILITY_ID: MARKET_API_VERSION,
        ADVICE_CAPABILITY_ID: ADVICE_API_VERSION,
    }
)
_CAPABILITY_INTERFACES: Mapping[str, type[Any]] = MappingProxyType(
    {
        SOURCES_CAPABILITY_ID: SourcesCapability,
        MARKET_CAPABILITY_ID: MarketCapability,
        ADVICE_CAPABILITY_ID: AdviceCapability,
    }
)
_LOAD_DIAGNOSTICS: Mapping[str, str] = MappingProxyType(
    {
        "插件目录缺少 pyproject.toml": "检查失败：插件目录缺少 pyproject.toml。",
        "无法读取 pyproject.toml": "检查失败：无法读取 pyproject.toml。",
        "pyproject.toml 不是有效的 TOML 文件": "检查失败：pyproject.toml 不是有效的 TOML 文件。",
        "pyproject.toml 顶层结构无效": "检查失败：pyproject.toml 顶层结构无效。",
        "pyproject.toml 缺少 [project] 声明": "检查失败：pyproject.toml 缺少 [project] 声明。",
        "pyproject.toml [project] 缺少必填字段": "检查失败：pyproject.toml 的 [project] 缺少必填字段（name、version、requires-python）。",
        "pyproject.toml 缺少有效的 [project].name 包名": "检查失败：pyproject.toml 缺少有效的 [project].name 包名。",
        "pyproject.toml 缺少 [tool.tradedag] 插件声明": "检查失败：pyproject.toml 缺少 [tool.tradedag] 插件声明。",
        "[tool.tradedag] 包含未定义的字段": "检查失败：[tool.tradedag] 包含未定义的字段。",
        "[tool.tradedag] 缺少必填字段": "检查失败：[tool.tradedag] 缺少必填字段。",
        'pyproject.toml 须在 [project.entry-points."tradedag.plugins"] 声明唯一且与 plugin_id 一致的入口点': (
            '检查失败：pyproject.toml 须在 [project.entry-points."tradedag.plugins"] 声明唯一且与 plugin_id 一致的入口点。'
        ),
        "pyproject.toml 缺少有效的 tradedag.plugins 入口点声明": "检查失败：pyproject.toml 缺少有效的 tradedag.plugins 入口点声明。",
        "已安装插件包缺少 pyproject.toml 插件声明": "检查失败：已安装插件包缺少 pyproject.toml 插件声明。",
        "已安装插件包的 entry_points 与 pyproject.toml 声明不一致": "检查失败：已安装插件包的 entry_points 与 pyproject.toml 声明不一致。",
        "无法定位插件入口模块源码": "检查失败：无法根据 entry-point 定位插件入口模块源码。",
        "无法解析插件入口模块": "检查失败：无法解析插件入口模块。",
        "导入插件模块失败": "检查失败：导入插件模块失败。",
        "须导出继承自 Plugin 的类": "检查失败：入口点须导出继承自 Plugin 的类。",
        "须导出实现全部抽象方法的 Plugin 类": "检查失败：须导出实现全部抽象方法的 Plugin 类。",
        "须导出实现全部抽象方法的能力类": "检查失败：能力接口实现未实现全部抽象方法。",
        "插件身份格式无效": "检查失败：插件 plugin_id 格式无效。",
        "插件名称不能为空": "检查失败：插件名称不能为空。",
        "插件版本须为有效的版本号": "检查失败：插件版本须为有效的版本号。",
        "插件框架主版本须为正整数": "检查失败：插件框架主版本须为正整数。",
        "插件 Python 版本要求格式无效": "检查失败：插件 requires-python 格式无效。",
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
        "能力接口方法签名与当前版本契约不匹配": "检查失败：能力接口实现或方法签名与当前版本契约不匹配。",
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

type _UntrustedFailure = Exception | SystemExit


@dataclass(frozen=True)
class _UntrustedOutcome[T]:
    value: T | None = None
    failure: _UntrustedFailure | None = None


class _UntrustedBoundary:
    def __init__(self) -> None:
        self.failure: _UntrustedFailure | None = None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool:
        if exc is None or not isinstance(exc, (Exception, SystemExit)):
            return False
        self.failure = exc
        return True


def _capture_untrusted[T](action: Callable[[], T]) -> _UntrustedOutcome[T]:
    value: T | None = None
    with _UntrustedBoundary() as boundary:
        value = action()
    return _UntrustedOutcome(value=value, failure=boundary.failure)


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
    检查插件类导出形态与配置字段声明；静态元数据统一由 `pyproject.toml` 提供。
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
    """
    with _FRESH_LOCK:
        _FRESH_PREFIXES.pop(prefix, None)
    for name in tuple(sys.modules):
        if name == prefix or name.startswith(prefix + "."):
            del sys.modules[name]


def _resolve_package_location(
    directory: Path,
    top_module: str,
    pyproject_data: Mapping[str, Any] | None = None,
) -> tuple[Path, bool] | None:
    if pyproject_data is not None:
        tool = pyproject_data.get("tool")
        setuptools_cfg = tool.get("setuptools") if isinstance(tool, Mapping) else None
        pkg_dir = setuptools_cfg.get("package-dir") if isinstance(setuptools_cfg, Mapping) else None
        if isinstance(pkg_dir, Mapping):
            explicit = pkg_dir.get(top_module)
            if isinstance(explicit, str):
                candidate = (directory / explicit).resolve()
                if (candidate / "__init__.py").is_file():
                    return candidate, True
            root_map = pkg_dir.get("")
            if isinstance(root_map, str):
                base = (directory / root_map).resolve()
                if (base / top_module / "__init__.py").is_file():
                    return base / top_module, True
                if (base / f"{top_module}.py").is_file():
                    return base / f"{top_module}.py", False

    for base in (directory, directory / "src"):
        pkg_candidate = base / top_module
        if (pkg_candidate / "__init__.py").is_file():
            return pkg_candidate.resolve(), True
        file_candidate = base / f"{top_module}.py"
        if file_candidate.is_file():
            return file_candidate.resolve(), False

    if (directory / "__init__.py").is_file() and directory.name == top_module:
        return directory.resolve(), True
    return None


def _resolve_attr(obj: Any, attr_path: str) -> Any:
    current = obj
    for part in attr_path.split("."):
        current = getattr(current, part, None)
        if current is None:
            return None
    return current


def _method_signature_compatible(subclass: type[Any], method_name: str, expected_fn: Any) -> bool:
    actual_attr = getattr(subclass, method_name, None)
    if not callable(actual_attr):
        return False
    try:
        expected_sig = inspect.signature(expected_fn)
        actual_sig = inspect.signature(actual_attr)
    except ValueError, TypeError:
        return False

    static_member = inspect.getattr_static(subclass, method_name, None)
    needs_self = not isinstance(static_member, (staticmethod, classmethod))

    expected_params = list(expected_sig.parameters.values())
    if expected_params and expected_params[0].name == "self":
        expected_params = expected_params[1:]

    sentinel = object()
    all_pos: list[object] = [sentinel] if needs_self else []
    required_pos: list[object] = [sentinel] if needs_self else []
    all_kw: dict[str, object] = {}
    required_kw: dict[str, object] = {}

    for param in expected_params:
        has_default = param.default is not inspect.Parameter.empty
        if param.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD):
            all_pos.append(sentinel)
            if not has_default:
                required_pos.append(sentinel)
        elif param.kind == inspect.Parameter.KEYWORD_ONLY:
            all_kw[param.name] = sentinel
            if not has_default:
                required_kw[param.name] = sentinel

    try:
        actual_sig.bind(*all_pos, **all_kw)
        actual_sig.bind(*required_pos, **required_kw)
    except TypeError:
        return False
    return True


def validate_capability_signature(capability_cls: type[Any], interface: type[Any]) -> None:
    """
    校验能力子类非抽象且全部公开方法签名兼容指定能力接口契约。
    """
    if inspect.isabstract(capability_cls):
        raise PluginLoadError("须导出实现全部抽象方法的能力类")
    for name, member in interface.__dict__.items():
        if name.startswith("_") or not inspect.isfunction(member):
            continue
        if not _method_signature_compatible(capability_cls, name, member):
            raise PluginIncompatibleError("能力接口方法签名与当前版本契约不匹配")


def _validate_loaded_capabilities(module_prefix: str, declared_capabilities: Mapping[str, int]) -> None:
    if not declared_capabilities:
        return
    loaded_modules = [
        mod
        for mod_name, mod in tuple(sys.modules.items())
        if mod is not None and (mod_name == module_prefix or mod_name.startswith(module_prefix + "."))
    ]
    if not loaded_modules:
        return

    for cap_id, cap_ver in declared_capabilities.items():
        interface = _CAPABILITY_INTERFACES.get(cap_id)
        if interface is None or KNOWN_CAPABILITY_VERSIONS.get(cap_id) != cap_ver:
            continue
        discovered: list[type[Any]] = []
        seen: set[type[Any]] = set()
        for mod in loaded_modules:
            for obj in vars(mod).values():
                if not isinstance(obj, type) or obj in seen or obj is interface:
                    continue
                obj_mod = getattr(obj, "__module__", "")
                if not (obj_mod == module_prefix or obj_mod.startswith(module_prefix + ".")):
                    continue
                if issubclass(obj, interface):
                    seen.add(obj)
                    discovered.append(obj)
        if not discovered:
            continue
        for candidate in discovered:
            if inspect.isabstract(candidate):
                has_subclass = any(other is not candidate and issubclass(other, candidate) for other in discovered)
                if not has_subclass:
                    raise PluginLoadError("须导出实现全部抽象方法的能力类")
                continue
            validate_capability_signature(candidate, interface)


def _import_from_package_location(
    location: Path,
    is_package: bool,
    submodules: Sequence[str],
    attr_path: str,
    plugin_id: str,
    *,
    fresh_source: bool = False,
    declared_capabilities: Mapping[str, int] | None = None,
) -> type[Plugin]:
    prefix = f"_plugin_{plugin_id}_{uuid4().hex}"
    try:
        if is_package:
            init_file = location / "__init__.py"
            if not init_file.is_file():
                raise PluginLoadError("无法定位插件入口模块源码")
            _register_fresh_prefix(prefix, location)
            if fresh_source:
                spec = importlib.util.spec_from_file_location(
                    prefix,
                    init_file,
                    loader=_FreshSourceLoader(prefix, str(init_file)),
                    submodule_search_locations=[str(location.resolve())],
                )
            else:
                spec = importlib.util.spec_from_file_location(
                    prefix,
                    init_file,
                    submodule_search_locations=[str(location.resolve())],
                )
            if spec is None or spec.loader is None:
                raise PluginLoadError("无法解析插件入口模块")
            root_mod = importlib.util.module_from_spec(spec)
            sys.modules[prefix] = root_mod
            try:
                spec.loader.exec_module(root_mod)
                target_mod = root_mod
                if submodules:
                    target_name = ".".join((prefix, *submodules))
                    target_mod = importlib.import_module(target_name)
            except (Exception, SystemExit) as exc:
                raise PluginLoadError("导入插件模块失败") from exc
        else:
            if submodules:
                raise PluginLoadError("无法定位插件入口模块源码")
            loader = _FreshSourceLoader(prefix, str(location)) if fresh_source else None
            spec = importlib.util.spec_from_file_location(prefix, location, loader=loader)
            if spec is None or spec.loader is None:
                raise PluginLoadError("无法解析插件入口模块")
            target_mod = importlib.util.module_from_spec(spec)
            sys.modules[prefix] = target_mod
            try:
                spec.loader.exec_module(target_mod)
            except (Exception, SystemExit) as exc:
                raise PluginLoadError("导入插件模块失败") from exc

        plugin = _resolve_attr(target_mod, attr_path)
        if not isinstance(plugin, type) or not issubclass(plugin, Plugin):
            raise PluginLoadError("须导出继承自 Plugin 的类")
        validate_plugin(plugin)
        if declared_capabilities:
            _validate_loaded_capabilities(prefix, declared_capabilities)
        return plugin
    except PluginLoadError, PluginIncompatibleError:
        cleanup_plugin_modules(prefix)
        raise
    except BaseException as exc:
        cleanup_plugin_modules(prefix)
        if isinstance(exc, (Exception, SystemExit)):
            raise PluginLoadError("导入插件模块失败") from exc
        raise


def _parse_entry_point_value(entry_point: str) -> tuple[str, tuple[str, ...], str]:
    module_part, _, attr_part = entry_point.partition(":")
    if not module_part or not attr_part:
        raise PluginLoadError("pyproject.toml 缺少有效的 tradedag.plugins 入口点声明")
    parts = module_part.split(".")
    return parts[0], tuple(parts[1:]), attr_part


def _locate_distribution_package(
    dist: importlib.metadata.Distribution,
    top_module: str,
) -> tuple[Path, bool] | None:
    direct = read_direct_url(dist)
    if direct.local_path is not None and direct.local_path.is_dir():
        pyproject_path = direct.local_path / PLUGIN_MANIFEST_NAME
        pyproject_data: Mapping[str, Any] | None = None
        if pyproject_path.is_file():
            try:
                _, pyproject_data = parse_pyproject_text(pyproject_path.read_text(encoding="utf-8"))
            except PluginLoadError, OSError, UnicodeDecodeError:
                pyproject_data = None
        found = _resolve_package_location(direct.local_path, top_module, pyproject_data)
        if found is not None:
            return found

    if dist.files:
        for file in dist.files:
            parts = file.parts
            if parts == (top_module, "__init__.py"):
                located = Path(str(dist.locate_file(file))).parent
                if located.is_dir():
                    return located.resolve(), True
            if parts == (f"{top_module}.py",):
                located = Path(str(dist.locate_file(file)))
                if located.is_file():
                    return located.resolve(), False
    return None


def load_plugin_descriptor(
    directory: Path,
    *,
    capability_versions: Mapping[str, int] | None = None,
    python_version: tuple[int, int, int] | None = None,
    fresh_source: bool = False,
) -> PluginDescriptor:
    """
    先读取并校验 `<directory>/pyproject.toml`，兼容通过后再按 `tradedag.plugins` 入口点导入 `Plugin` 类；不调用 `start()`。
    """
    manifest_path = directory / PLUGIN_MANIFEST_NAME
    if not manifest_path.is_file():
        raise PluginLoadError("插件目录缺少 pyproject.toml")
    try:
        raw_text = manifest_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PluginLoadError("无法读取 pyproject.toml") from exc
    manifest, raw_toml = parse_pyproject_text(raw_text)
    validate_manifest(
        manifest,
        capability_versions=capability_versions,
        python_version=python_version,
    )
    top_module, submodules, attr_path = _parse_entry_point_value(manifest.entry_point)
    located = _resolve_package_location(directory, top_module, raw_toml)
    if located is None:
        raise PluginLoadError("无法定位插件入口模块源码")
    plugin_cls = _import_from_package_location(
        located[0],
        located[1],
        submodules,
        attr_path,
        manifest.plugin_id,
        fresh_source=fresh_source,
        declared_capabilities=manifest.capabilities,
    )
    return PluginDescriptor(manifest=manifest, plugin_class=plugin_cls)


def load_distribution_plugin(
    dist: importlib.metadata.Distribution,
    *,
    capability_versions: Mapping[str, int] | None = None,
    python_version: tuple[int, int, int] | None = None,
    fresh_source: bool = False,
    cached_pyproject_texts: Mapping[tuple[str, str], str] | None = None,
) -> PluginDescriptor:
    """
    从已安装的 Python 发行版静态校验 `pyproject.toml`，兼容通过后再导入 `Plugin` 类；不调用 `start()`。
    """
    manifest = load_distribution_manifest(dist, cached_pyproject_texts=cached_pyproject_texts)
    validate_manifest(
        manifest,
        capability_versions=capability_versions,
        python_version=python_version,
    )
    top_module, submodules, attr_path = _parse_entry_point_value(manifest.entry_point)
    located = _locate_distribution_package(dist, top_module)
    if located is not None:
        plugin_cls = _import_from_package_location(
            located[0],
            located[1],
            submodules,
            attr_path,
            manifest.plugin_id,
            fresh_source=fresh_source,
            declared_capabilities=manifest.capabilities,
        )
        return PluginDescriptor(manifest=manifest, plugin_class=plugin_cls)

    dist_eps = [
        ep for ep in dist.entry_points if ep.group == PLUGIN_ENTRY_POINT_GROUP and ep.name == manifest.plugin_id
    ]
    if not dist_eps:
        raise PluginLoadError("无法定位插件入口模块源码")
    try:
        loaded_obj = dist_eps[0].load()
    except (Exception, SystemExit) as exc:
        raise PluginLoadError("导入插件模块失败") from exc
    if not isinstance(loaded_obj, type) or not issubclass(loaded_obj, Plugin):
        raise PluginLoadError("须导出继承自 Plugin 的类")
    validate_plugin(loaded_obj)
    _validate_loaded_capabilities(top_module, manifest.capabilities)
    return PluginDescriptor(manifest=manifest, plugin_class=loaded_obj)


def load_plugin(directory: Path) -> PluginDescriptor:
    """
    加载并校验本地插件包目录的描述符，不实例化插件也不调用 `start()`。
    """
    return load_plugin_descriptor(directory)


def format_plugin_failure(failure: BaseException) -> str:
    """
    将插件清单、兼容性或配置异常转换为固定脱敏中文说明。
    """
    if isinstance(failure, PluginIncompatibleError):
        return _INCOMPATIBLE_DIAGNOSTICS.get(str(failure), "检查失败：插件与当前宿主环境不兼容。")
    if isinstance(failure, PluginLoadError):
        return _LOAD_DIAGNOSTICS.get(
            str(failure),
            "检查失败：请检查 pyproject.toml 清单、tradedag.plugins 入口点、Plugin 导出与配置字段定义。",
        )
    if isinstance(failure, PluginConfigError):
        return _CONFIG_DIAGNOSTICS.get(str(failure), "检查失败：配置文件未通过插件配置校验。")
    return "检查失败：请检查 pyproject.toml 清单、tradedag.plugins 入口点、Plugin 导出与配置字段定义。"


def check_plugin(
    directory: Path,
    *,
    config_path: Path | None = None,
    capability_versions: Mapping[str, int] | None = None,
    python_version: tuple[int, int, int] | None = None,
) -> tuple[bool, str]:
    """
    离线检查插件包目录的 `pyproject.toml` 清单、入口点导出类及可选配置，不构造实例也不调用 `start()`。
    """
    try:
        resolved = directory.resolve()
        is_dir = resolved.is_dir()
    except OSError:
        return False, "检查失败：插件目录不存在或无法访问。"
    if not is_dir:
        return False, "检查失败：插件目录不存在或不是有效目录。"
    if not (resolved / PLUGIN_MANIFEST_NAME).is_file():
        return False, _LOAD_DIAGNOSTICS["插件目录缺少 pyproject.toml"]

    expected_capabilities = KNOWN_CAPABILITY_VERSIONS if capability_versions is None else capability_versions
    descriptor: PluginDescriptor | None = None
    try:
        loaded = _capture_untrusted(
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
            normalized = _capture_untrusted(lambda: normalize_config(plugin, values))
            if normalized.failure is not None:
                return False, format_plugin_failure(normalized.failure)

        caps_summary = ", ".join(f"{cap_id}:v{ver}" for cap_id, ver in sorted(manifest.capabilities.items()))
        config_note = "，配置校验通过" if config_path is not None else ""
        summary = (
            f"检查通过：{manifest.plugin_id}（{manifest.name}）{manifest.version}，"
            f"包 {manifest.package_name}，框架 v{manifest.framework_version}，"
            f"Python {manifest.requires_python}，能力 {caps_summary}{config_note}；"
            "未调用 start()，尚未验证真实外部操作。"
        )
        return True, summary
    finally:
        if descriptor is not None:
            module_prefix = descriptor.plugin_class.__module__.split(".")[0]
            if module_prefix.startswith("_plugin_"):
                cleanup_plugin_modules(module_prefix)


__all__ = [
    "KNOWN_CAPABILITY_VERSIONS",
    "PLUGIN_ENTRY_POINT_GROUP",
    "PLUGIN_MANIFEST_NAME",
    "DirectUrlInfo",
    "PluginConfigError",
    "PluginDescriptor",
    "PluginIncompatibleError",
    "PluginLoadError",
    "PluginManifest",
    "PluginSourceKind",
    "canonicalize_package_name",
    "check_plugin",
    "cleanup_plugin_modules",
    "compare_version_strings",
    "format_plugin_failure",
    "load_distribution_manifest",
    "load_distribution_plugin",
    "load_plugin",
    "load_plugin_descriptor",
    "load_plugin_manifest",
    "normalize_config",
    "parse_plugin_manifest",
    "parse_pyproject_text",
    "read_direct_url",
    "validate_capability_signature",
    "validate_config_fields",
    "validate_manifest",
    "validate_plugin",
]
