"""
本机工作台配置存储；插件配置与能力选择整份原子替换写入，并与备份共用进程锁。
"""

import json
import os
import re
from collections.abc import Sequence
from threading import RLock
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import uuid4

from contracts.common import Problem, Rejected
from management.workbench_forms import ConnectionView
from storage.workbench import CONFIG_NAME, FormatError, WorkbenchDatabase

type ConfigValue = str | int | bool

ConnectionId = Literal["gushi", "eltdx"]
DEFAULTS: dict[ConnectionId, str] = {"gushi": "https://www.gushi.in/quant_api/v1/", "eltdx": ""}


def _endpoint(kind: ConnectionId, value: str) -> bool:
    if not value:
        return kind == "eltdx"
    if any(ord(c) < 32 for c in value) or any(c in value for c in "@?#"):
        return False
    if " " in value:
        return False
    if kind == "eltdx":
        match = re.fullmatch(r"[a-zA-Z0-9.-]+:([0-9]{1,5})", value)
        return bool(match and 0 < int(match[1]) < 65536)
    try:
        url = urlsplit(value)
        return url.scheme == "https" and bool(url.hostname) and not url.username and "\\" not in value and url.port != 0
    except ValueError:
        return False


def _is_config_value(value: Any) -> bool:
    return type(value) in (str, int, bool)


def _validate_plugins(raw: Any) -> dict[str, dict[str, ConfigValue]]:
    if not isinstance(raw, dict):
        raise FormatError("插件配置格式无效")
    parsed: dict[str, dict[str, ConfigValue]] = {}
    for plugin_id, values in raw.items():
        if not isinstance(plugin_id, str) or not plugin_id.strip() or not isinstance(values, dict):
            raise FormatError("插件配置项格式无效")
        entry: dict[str, ConfigValue] = {}
        for key, value in values.items():
            if not isinstance(key, str) or not key.strip() or not _is_config_value(value):
                raise FormatError("插件配置值类型无效")
            entry[key] = value
        parsed[plugin_id] = entry
    return parsed


def _validate_capabilities(raw: Any) -> dict[str, str | None | list[str]]:
    if not isinstance(raw, dict):
        raise FormatError("能力选择配置格式无效")
    parsed: dict[str, str | None | list[str]] = {}
    for capability_id, selection in raw.items():
        if not isinstance(capability_id, str) or not capability_id.strip():
            raise FormatError("能力标识格式无效")
        if selection is None:
            parsed[capability_id] = None
        elif isinstance(selection, str):
            if not selection.strip():
                raise FormatError("单选能力插件标识不能为空白")
            parsed[capability_id] = selection
        elif isinstance(selection, list):
            items: list[str] = []
            for item in selection:
                if not isinstance(item, str) or not item.strip():
                    raise FormatError("多选能力插件标识须为非空字符串")
                if item not in items:
                    items.append(item)
            parsed[capability_id] = items
        else:
            raise FormatError("能力选择值类型无效")
    return parsed


class Settings:
    """
    配置与备份共用进程锁，整份原子替换；插件配置与能力选择仅在下次启动生效。
    """

    def __init__(self, db: WorkbenchDatabase) -> None:
        self.path = db.directory / CONFIG_NAME
        self.lock = RLock()
        try:
            self.document: dict[str, Any] = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise FormatError("工作台配置文件无法解析") from exc
        if not isinstance(self.document, dict):
            raise FormatError("工作台配置根结构无效")
        connections = self.document.setdefault("connections", {})
        if not isinstance(connections, dict):
            raise FormatError("连接配置格式无效")
        for name, default in DEFAULTS.items():
            connections.setdefault(name, {"endpoint": default, "secret": ""})
        if "plugins" not in self.document or "capabilities" not in self.document:
            raise FormatError("插件配置或能力选择结构缺失")
        self._plugins = _validate_plugins(self.document["plugins"])
        self._capabilities = _validate_capabilities(self.document["capabilities"])

    def _save(self, updated: dict[str, Any]) -> None:
        tmp = self.path.with_name(f".{uuid4().hex}.tmp")
        with tmp.open("x", encoding="utf-8") as stream:
            json.dump(updated, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        tmp.replace(self.path)
        self.document = updated

    def plugin_config(self, plugin_id: str) -> dict[str, ConfigValue]:
        """
        返回指定插件当前保存的配置副本；未保存过时返回空字典。

        :param plugin_id: 插件标识。
        :return: 插件配置字典副本。
        """
        with self.lock:
            return dict(self._plugins.get(plugin_id, {}))

    def all_plugin_configs(self) -> dict[str, dict[str, ConfigValue]]:
        """
        返回全部已保存插件配置的副本映射。

        :return: 以插件标识为键的配置字典副本。
        """
        with self.lock:
            return {plugin_id: dict(values) for plugin_id, values in self._plugins.items()}

    def save_plugin_config(self, plugin_id: str, values: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        """
        原子保存已通过插件校验的单一插件配置。

        :param plugin_id: 插件标识。
        :param values: 归一化后的插件配置值字典。
        :return: 保存后的配置字典副本。
        """
        cleaned = _validate_plugins({plugin_id: dict(values)})[plugin_id]
        with self.lock:
            updated = json.loads(json.dumps(self.document))
            updated["plugins"][plugin_id] = dict(cleaned)
            self._save(updated)
            self._plugins[plugin_id] = dict(cleaned)
            return dict(cleaned)

    def single_selection(self, capability_id: str) -> str | None:
        """
        读取单选能力当前保存的插件标识；未选择时返回 None。

        :param capability_id: 能力标识。
        :return: 选中的插件标识或 None。
        :raises FormatError: 配置中该能力存储了非单选格式时抛出。
        """
        with self.lock:
            value = self._capabilities.get(capability_id)
            if value is None:
                return None
            if isinstance(value, str):
                return value
            raise FormatError("单选能力配置格式不符")

    def multiple_selection(self, capability_id: str) -> tuple[str, ...]:
        """
        读取多选能力当前保存的有序插件标识元组；未选择时返回空元组。

        :param capability_id: 能力标识。
        :return: 选中的插件标识元组。
        :raises FormatError: 配置中该能力存储了非多选格式时抛出。
        """
        with self.lock:
            value = self._capabilities.get(capability_id)
            if value is None:
                return ()
            if isinstance(value, list):
                return tuple(value)
            raise FormatError("多选能力配置格式不符")

    def set_single_selection(self, capability_id: str, plugin_id: str | None) -> str | None:
        """
        原子保存单选能力的插件选择；传入 None 表示不选用任何插件。

        :param capability_id: 能力标识。
        :param plugin_id: 选中的插件标识或 None。
        :return: 保存后的插件标识或 None。
        """
        if plugin_id is not None and (not isinstance(plugin_id, str) or not plugin_id.strip()):
            raise Rejected(Problem("invalid", "插件标识不能为空"))
        with self.lock:
            updated = json.loads(json.dumps(self.document))
            updated["capabilities"][capability_id] = plugin_id
            self._save(updated)
            self._capabilities[capability_id] = plugin_id
            return plugin_id

    def set_multiple_selection(self, capability_id: str, plugin_ids: Sequence[str]) -> tuple[str, ...]:
        """
        原子保存多选能力的有序去重插件标识列表。

        :param capability_id: 能力标识。
        :param plugin_ids: 选中的插件标识序列。
        :return: 保存后的去重插件标识元组。
        """
        deduped: list[str] = []
        for plugin_id in plugin_ids:
            if not isinstance(plugin_id, str) or not plugin_id.strip():
                raise Rejected(Problem("invalid", "插件标识不能为空"))
            if plugin_id not in deduped:
                deduped.append(plugin_id)
        with self.lock:
            updated = json.loads(json.dumps(self.document))
            updated["capabilities"][capability_id] = list(deduped)
            self._save(updated)
            self._capabilities[capability_id] = list(deduped)
            return tuple(deduped)

    def save_plugin_and_single_selection(
        self,
        capability_id: str,
        plugin_id: str | None,
        values: dict[str, ConfigValue] | None = None,
    ) -> None:
        """
        在一次原子写入中同时保存单选能力选择及对应插件配置。

        :param capability_id: 单选能力标识。
        :param plugin_id: 选中的插件标识或 None。
        :param values: 可选的插件配置值字典；仅当 plugin_id 非空且提供时写入。
        """
        if plugin_id is not None and (not isinstance(plugin_id, str) or not plugin_id.strip()):
            raise Rejected(Problem("invalid", "插件标识不能为空"))
        cleaned = _validate_plugins({plugin_id: dict(values)})[plugin_id] if plugin_id and values is not None else None
        with self.lock:
            updated = json.loads(json.dumps(self.document))
            updated["capabilities"][capability_id] = plugin_id
            if plugin_id and cleaned is not None:
                updated["plugins"][plugin_id] = dict(cleaned)
            self._save(updated)
            self._capabilities[capability_id] = plugin_id
            if plugin_id and cleaned is not None:
                self._plugins[plugin_id] = dict(cleaned)

    def parameters(self, kind: ConnectionId) -> tuple[str, str]:
        """
        仅供宿主构造旧直连适配器时读取位置与凭据。
        """
        with self.lock:
            entry = self.document["connections"][kind]
            return entry["endpoint"], entry["secret"]

    def view(self, kind: ConnectionId) -> ConnectionView:
        """
        返回不含凭据的已保存旧连接设置。
        """
        endpoint, secret = self.parameters(kind)
        return ConnectionView(connection_id=kind, endpoint=endpoint, credential_configured=bool(secret))

    def update(self, kind: ConnectionId, field: Literal["endpoint", "secret"], value: str) -> ConnectionView:
        """
        校验旧连接位置后原子覆盖写入；重复提交相同设置结果不变。
        """
        if field == "endpoint" and not _endpoint(kind, value):
            raise Rejected(Problem("invalid", "连接位置不合法或含凭据"))
        with self.lock:
            updated = json.loads(json.dumps(self.document))
            updated["connections"][kind][field] = value
            self._save(updated)
        return self.view(kind)
