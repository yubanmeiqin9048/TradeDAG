"""
本机工作台配置存储；插件配置与能力选择整份原子替换写入，并与备份共用进程锁。
"""

import copy
import json
import os
from collections.abc import Callable, Sequence
from threading import RLock
from typing import Any
from uuid import uuid4

from contracts.common import Problem, Rejected
from storage.database import CONFIG_NAME, FormatError, WorkbenchDatabase

type ConfigValue = str | int | bool


def _is_config_value(value: Any) -> bool:
    return type(value) in (str, int, bool)


def _validate_plugin_entry(plugin_id: str, values: Any) -> dict[str, ConfigValue]:
    if not isinstance(plugin_id, str) or not plugin_id.strip() or not isinstance(values, dict):
        raise FormatError("插件配置项格式无效")
    entry: dict[str, ConfigValue] = {}
    for key, value in values.items():
        if not isinstance(key, str) or not key.strip() or not _is_config_value(value):
            raise FormatError("插件配置值类型无效")
        entry[key] = value
    return entry


def _load_plugins(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise FormatError("插件配置格式无效")
    return copy.deepcopy(raw)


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
        if "connections" in self.document or "terminal" in self.document:
            raise FormatError("工作台配置包含已移除的旧配置键，请先离线迁移")
        if "plugins" not in self.document or "capabilities" not in self.document:
            raise FormatError("插件配置或能力选择结构缺失")
        self._plugins = _load_plugins(self.document["plugins"])
        self._capabilities = _validate_capabilities(self.document["capabilities"])

    def _save(self, updated: dict[str, Any]) -> None:
        tmp = self.path.with_name(f".{uuid4().hex}.tmp")
        with tmp.open("x", encoding="utf-8") as stream:
            json.dump(updated, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        tmp.replace(self.path)
        self.document = updated

    def plugin_config(self, plugin_id: str) -> Any:
        """
        返回指定插件当前保存的原始配置副本；未保存过时返回空字典。

        单个插件配置项在文件中损坏时原样返回，交由插件管理器按该插件隔离为配置无效。

        :param plugin_id: 插件标识。
        :return: 插件配置副本。
        """
        with self.lock:
            if plugin_id not in self._plugins:
                return {}
            return copy.deepcopy(self._plugins[plugin_id])

    def all_plugin_configs(self) -> dict[str, Any]:
        """
        返回全部已保存插件配置的副本映射。

        :return: 以插件标识为键的配置副本映射。
        """
        with self.lock:
            return copy.deepcopy(self._plugins)

    def save_plugin_config(self, plugin_id: str, values: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        """
        原子保存已通过插件校验的单一插件配置。

        :param plugin_id: 插件标识。
        :param values: 归一化后的插件配置值字典。
        :return: 保存后的配置字典副本。
        """
        return self.update_plugin_config(plugin_id, lambda _current: dict(values))

    def update_plugin_config(
        self,
        plugin_id: str,
        updater: Callable[[Any], dict[str, ConfigValue]],
    ) -> dict[str, ConfigValue]:
        """
        在同一进程锁内原子读取当前原始配置、执行合并与校验回调并写回单一插件配置。

        :param plugin_id: 插件标识。
        :param updater: 接收当前原始配置副本并返回待持久化配置字典的回调。
        :return: 保存后的配置字典副本。
        """
        with self.lock:
            current = copy.deepcopy(self._plugins[plugin_id]) if plugin_id in self._plugins else {}
            values = updater(current)
            cleaned = _validate_plugin_entry(plugin_id, dict(values))
            updated = copy.deepcopy(self.document)
            updated["plugins"][plugin_id] = dict(cleaned)
            self._save(updated)
            self._plugins[plugin_id] = dict(cleaned)
            return dict(cleaned)

    def remove_plugin_config_key(self, plugin_id: str, key: str) -> bool:
        """
        在同一进程锁内原子移除指定插件配置中的单个键，避免与并发保存交错。

        :param plugin_id: 插件标识。
        :param key: 待移除的字段键名。
        :return: 原配置为字典且包含该键并成功移除时返回 True，否则返回 False。
        """
        with self.lock:
            current = self._plugins.get(plugin_id)
            if not isinstance(current, dict) or key not in current:
                return False
            updated = copy.deepcopy(self.document)
            updated_entry = dict(current)
            updated_entry.pop(key, None)
            updated["plugins"][plugin_id] = updated_entry
            self._save(updated)
            self._plugins[plugin_id] = updated_entry
            return True

    def delete_plugin_config(self, plugin_id: str) -> bool:
        """
        在同一进程锁内原子删除指定插件在当前数据目录中的全部配置与凭据。

        :param plugin_id: 插件标识。
        :return: 原本存在配置项并已删除时返回 True，否则返回 False。
        """
        with self.lock:
            if plugin_id not in self._plugins:
                return False
            updated = copy.deepcopy(self.document)
            updated["plugins"].pop(plugin_id, None)
            self._save(updated)
            self._plugins.pop(plugin_id, None)
            return True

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
        return self.update_multiple_selection(capability_id, lambda _current: plugin_ids)

    def update_multiple_selection(
        self, capability_id: str, updater: Callable[[tuple[str, ...]], Sequence[str]]
    ) -> tuple[str, ...]:
        """
        在同一进程锁内读取多选能力、校验新选择并写回；回调抛出异常时保留原配置。

        :param capability_id: 能力标识。
        :param updater: 接收当前有序选择并提供新选择的回调。
        :return: 保存后的去重插件标识元组。
        """
        with self.lock:
            deduped: list[str] = []
            for plugin_id in updater(self.multiple_selection(capability_id)):
                if not isinstance(plugin_id, str) or not plugin_id.strip():
                    raise Rejected(Problem("invalid", "插件标识不能为空"))
                if plugin_id not in deduped:
                    deduped.append(plugin_id)
            updated = json.loads(json.dumps(self.document))
            updated["capabilities"][capability_id] = deduped
            self._save(updated)
            self._capabilities[capability_id] = deduped
            return tuple(deduped)
