"""
通用插件基础契约；仅依赖标准库与 contracts 公共时钟协议。
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import ClassVar, Literal, Protocol

from contracts.common import Clock

FRAMEWORK_VERSION = 1
type ConfigValue = str | int | bool
type ConfigFieldKind = Literal["text", "path", "integer", "boolean", "choice", "secret"]


class StopSignal(Protocol):
    """
    只读协作停止信号；插件在网络等待、分页或实际发送点前检查宿主是否已停止或本次调用已到期。
    """

    def is_set(self) -> bool:
        """
        返回是否应停止当前外部操作。
        """
        ...


class SystemClock:
    """
    独立调用插件或默认宿主运行时使用的系统时钟。
    """

    def now(self) -> datetime:
        """
        返回 UTC 时区的当前时刻。

        :return: 带 UTC 时区的墙钟时刻。
        """
        return datetime.now(UTC)

    def monotonic(self) -> float:
        """
        返回单调时钟秒数。

        :return: 用于截止时间与耗时计算的单调秒数。
        """
        return time.monotonic()


@dataclass(frozen=True)
class PluginContext:
    """
    宿主注入插件实例的最小运行上下文，仅暴露时钟。
    """

    clock: Clock


@dataclass(frozen=True)
class ConfigField:
    """
    插件声明的通用配置字段；宿主据此渲染表单、校验类型与必填并托管敏感项。
    """

    key: str
    label: str
    kind: ConfigFieldKind
    description: str
    required: bool = True
    choices: tuple[str, ...] = ()
    default: ConfigValue | None = None


class Plugin(ABC):
    """
    插件目录 `__init__.py` 导出的插件容器基类。

    构造函数只保存配置和上下文，不连接外部系统或导入重型依赖；
    资源申请放在 `start()`，按能力返回能力对象，释放放在 `close()`。
    """

    plugin_id: ClassVar[str]
    name: ClassVar[str]
    version: ClassVar[str]
    framework_version: ClassVar[int]
    capabilities: ClassVar[dict[str, int]]
    dependencies: ClassVar[tuple[str, ...]] = ()

    def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
        self.config: dict[str, ConfigValue] = dict(config)
        self.context: PluginContext = context

    @classmethod
    @abstractmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        """
        返回本插件声明的全部配置字段定义。

        :return: 有序的配置字段元组。
        """
        ...

    @classmethod
    @abstractmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        """
        校验并归一化已通过基础类型检查的配置值；不得连接外部系统。

        :param config: 已由宿主补全默认值并校验类型的配置字典副本。
        :return: 校验并归一化后的配置字典。
        :raises ValueError: 配置值不满足插件专属约束时抛出。
        """
        ...

    @abstractmethod
    def start(self) -> None:
        """
        申请外部资源、按需导入重型依赖并准备能力对象。
        """
        ...

    @abstractmethod
    def capability(self, capability_id: str) -> object | None:
        """
        按能力标识返回对应的能力对象；未提供时返回 None。

        :param capability_id: 宿主请求的能力标识。
        :return: 满足对应能力契约的对象，或 None。
        """
        ...

    @abstractmethod
    def close(self) -> None:
        """
        释放插件持有的全部外部资源；宿主在排空所有能力包装后仅调用一次。
        """
        ...
