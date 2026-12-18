"""
工作台公开插件契约包；插件仅允许从 `app.plugin_api` 及其能力子包导入所需类型。
"""

from contracts.common import Clock, Problem, Rejected, Security, market_for
from contracts.data import (
    Bar,
    BookLevel,
    History,
    InputSpec,
    LimitEvent,
    LimitEvents,
    Quote,
    SecurityFacts,
    Stamp,
)
from contracts.diagnostics import logger

from .loading import (
    KNOWN_CAPABILITY_VERSIONS,
    PluginConfigError,
    PluginIncompatibleError,
    PluginLoadError,
    check_plugin,
    load_plugin,
    load_plugin_class,
    normalize_config,
    validate_config_fields,
    validate_plugin,
    validate_plugin_metadata,
)
from .plugin import (
    FRAMEWORK_VERSION,
    ConfigField,
    ConfigFieldKind,
    ConfigValue,
    Plugin,
    PluginContext,
    StopSignal,
    SystemClock,
)

__all__ = [
    "FRAMEWORK_VERSION",
    "KNOWN_CAPABILITY_VERSIONS",
    "Bar",
    "BookLevel",
    "Clock",
    "ConfigField",
    "ConfigFieldKind",
    "ConfigValue",
    "History",
    "InputSpec",
    "LimitEvent",
    "LimitEvents",
    "Plugin",
    "PluginConfigError",
    "PluginContext",
    "PluginIncompatibleError",
    "PluginLoadError",
    "Problem",
    "Quote",
    "Rejected",
    "Security",
    "SecurityFacts",
    "Stamp",
    "StopSignal",
    "SystemClock",
    "check_plugin",
    "load_plugin",
    "load_plugin_class",
    "logger",
    "market_for",
    "normalize_config",
    "validate_config_fields",
    "validate_plugin",
    "validate_plugin_metadata",
]
