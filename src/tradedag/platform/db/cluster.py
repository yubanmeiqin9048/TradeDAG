from __future__ import annotations

import copy
import json
import os
import sqlite3
from collections.abc import Callable, Generator, Sequence
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from threading import RLock
from typing import Any, Literal, Self
from uuid import UUID, uuid4

from tradedag_sdk.plugin import ConfigValue

from tradedag.kernel.errors import FormatError
from tradedag.kernel.tx import ReadTx, WriteTx
from tradedag.kernel.types import ChangeTopic, Problem, Rejected

from .schema import CORE_SCHEMA, SchemaComponent, install_components, verify_schema
from .tx_runtime import run_read_tx, run_write_tx

CONFIG_FORMAT = "trading.workbench.config/3"
BACKUP_FORMAT = "trading.workbench.backup/1"
DATABASE_NAME = "workbench.sqlite3"
CONFIG_NAME = "workbench.json"
MARKET_HISTORY_DATABASE_NAME = "market_history_cache.sqlite3"
SOURCE_HISTORY_DATABASE_NAME = "source_history_cache.sqlite3"
BACKTEST_DATABASE_NAME = "backtest-v5.sqlite3"
APPLICATION_ID = 0x54574231
SCHEMA_VERSION = 26
SQLiteError = sqlite3.Error


def _verify_identity(
    connection: sqlite3.Connection,
    store_id: UUID,
    components: tuple[SchemaComponent, ...],
) -> None:
    (version,) = connection.execute("PRAGMA user_version").fetchone()
    if version != SCHEMA_VERSION:
        raise FormatError(f"数据库版本 {version} 与工作台要求的版本 {SCHEMA_VERSION} 不兼容，拒绝打开")
    if connection.execute("PRAGMA application_id").fetchone() != (APPLICATION_ID,) or connection.execute(
        "SELECT store_id FROM workbench_identity"
    ).fetchall() != [(str(store_id),)]:
        raise FormatError("数据库格式或配对身份不符")
    verify_schema(connection, components)
    if connection.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
        raise FormatError("数据库完整性校验失败")


@dataclass(frozen=True)
class WorkbenchDatabase:
    """
    同一隔离目录的本机配置和主业务数据库以 store_id 配对。不持有常驻连接，仅向外暴露受限短事务句柄。
    """

    directory: Path
    store_id: UUID
    on_change: Callable[[tuple[ChangeTopic, ...]], None] | None = field(default=None, compare=False, repr=False)
    synchronous: Literal["FULL", "NORMAL", "OFF"] = field(default="FULL", compare=False, repr=False)
    components: tuple[SchemaComponent, ...] = field(default=(CORE_SCHEMA,), compare=False, repr=False)

    def __post_init__(self) -> None:
        if self.synchronous not in ("FULL", "NORMAL", "OFF"):
            raise ValueError(f"不支持的 SQLite 同步级别：{self.synchronous}")

    @classmethod
    def initialize(
        cls,
        directory: Path,
        *,
        components: tuple[SchemaComponent, ...] = (CORE_SCHEMA,),
    ) -> WorkbenchDatabase:
        """
        仅初始化不存在或为空的目录；按显式存储登记建库后写配置文件并通过 open 校验返回。

        :param directory: 目标隔离数据目录，必须不存在或为空。
        :param components: 待安装的显式存储域结构集合。
        :return: 已通过身份与结构校验的数据库句柄。
        :raises FormatError: 目录非空或初始化失败时抛出。
        """
        directory.mkdir(parents=True, exist_ok=True)
        if any(directory.iterdir()):
            raise FormatError("只能在空目录初始化新工作台")
        store_id = uuid4()
        path = directory / DATABASE_NAME
        path.touch(exist_ok=False)
        with closing(sqlite3.connect(path, isolation_level=None)) as connection:
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute(f"PRAGMA application_id={APPLICATION_ID}")
                connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                install_components(connection, components)
                connection.execute("INSERT INTO workbench_identity VALUES (?)", (str(store_id),))
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
        with (directory / CONFIG_NAME).open("x", encoding="utf-8") as config:
            json.dump(
                {
                    "format": CONFIG_FORMAT,
                    "store_id": str(store_id),
                    "plugins": {},
                    "capabilities": {},
                },
                config,
            )
        return cls.open(directory, components=components)

    @classmethod
    def open(
        cls,
        directory: Path,
        *,
        components: tuple[SchemaComponent, ...] = (CORE_SCHEMA,),
    ) -> WorkbenchDatabase:
        """
        验证双端身份、显式存储登记结构与数据库页完整性；不创建缺失文件，不根据文件名推断格式。
        以可写连接打开，使崩溃残留的 hot journal 在校验前被回滚；只读连接无法回滚而会误报格式无效。

        :param directory: 已初始化的隔离数据目录。
        :param components: 与初始化一致的存储域结构集合。
        :return: 通过校验的数据库句柄。
        :raises FormatError: 配置、库身份、存储结构不符或数据库损坏时抛出。
        """
        try:
            config = json.loads((directory / CONFIG_NAME).read_text(encoding="utf-8"))
            if config["format"] != CONFIG_FORMAT:
                raise ValueError
            store_id = UUID(config["store_id"])
            uri = (directory / DATABASE_NAME).resolve().as_uri()
            with closing(sqlite3.connect(f"{uri}?mode=rw", uri=True)) as connection:
                _verify_identity(connection, store_id, components)
        except FormatError:
            raise
        except (OSError, ValueError, KeyError, TypeError, AttributeError, sqlite3.DatabaseError) as exc:
            raise FormatError("配置或数据库的新格式身份无效，拒绝打开") from exc
        return cls(directory.resolve(), store_id, components=components)

    @contextmanager
    def write(self) -> Generator[WriteTx]:
        """
        取得写入权并返回受限写事务句柄；正常退出提交，异常回滚，禁止同调用链隐式嵌套。
        """
        uri = (self.directory / DATABASE_NAME).as_uri()

        def open_conn() -> sqlite3.Connection:
            conn = sqlite3.connect(f"{uri}?mode=rw", uri=True, isolation_level=None)
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute(f"PRAGMA synchronous={self.synchronous}")
            return conn

        with run_write_tx(open_conn, lambda conn: conn.close(), on_change=self.on_change) as tx:
            yield tx

    @contextmanager
    def read(self) -> Generator[ReadTx]:
        """
        在同一只读快照内提供受限只读事务句柄；退出即关闭，禁止同调用链隐式嵌套。
        """
        uri = (self.directory / DATABASE_NAME).as_uri()

        def open_conn() -> sqlite3.Connection:
            return sqlite3.connect(f"{uri}?mode=ro", uri=True, isolation_level=None)

        with run_read_tx(open_conn, lambda conn: conn.close()) as tx:
            yield tx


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
    本机工作台配置存储；配置与备份共用进程锁，整份原子替换写入。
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


class StorageCluster:
    """
    工作台数据目录下独立物理 SQLite 数据库（主业务库、历史行情缓存库、历史选股缓存库、历史回测库）与本机配置的统一生命周期入口。
    """

    def __init__(self, workbench: WorkbenchDatabase, settings: Settings) -> None:
        self.workbench = workbench
        self.settings = settings
        self.market_history_path = workbench.directory / MARKET_HISTORY_DATABASE_NAME
        self.source_history_path = workbench.directory / SOURCE_HISTORY_DATABASE_NAME
        self.backtests_path = workbench.directory / BACKTEST_DATABASE_NAME
        self._stack = ExitStack()
        self._closed = False

    @property
    def directory(self) -> Path:
        """
        返回当前数据目录绝对路径。
        """
        return self.workbench.directory

    @property
    def store_id(self) -> UUID:
        """
        返回主业务库与配置文件配对的稳定身份。
        """
        return self.workbench.store_id

    @classmethod
    def open(
        cls,
        directory: Path,
        *,
        components: tuple[SchemaComponent, ...] = (CORE_SCHEMA,),
        initialize_if_empty: bool = False,
        on_change: Callable[[tuple[ChangeTopic, ...]], None] | None = None,
        synchronous: Literal["FULL", "NORMAL", "OFF"] = "FULL",
    ) -> StorageCluster:
        """
        打开或按需在空目录初始化工作台存储集群，并统一解析主库、历史行情缓存库与回测库路径。

        :param directory: 已锁定或独立的工作台数据目录。
        :param components: 主业务库显式登记的存储域结构集合。
        :param initialize_if_empty: 目录不存在或为空时是否初始化新工作台。
        :param on_change: 主库写事务提交后发布变化主题的回调。
        :param synchronous: 主库 SQLite 同步级别。
        :return: 初始化并校验完毕的存储集群句柄。
        """
        if initialize_if_empty and (not directory.exists() or not any(directory.iterdir())):
            db = WorkbenchDatabase.initialize(directory, components=components)
        else:
            db = WorkbenchDatabase.open(directory, components=components)
        if on_change is not None or synchronous != "FULL":
            db = replace(db, on_change=on_change, synchronous=synchronous)
        return cls(db, Settings(db))

    def register_closer(self, closer: Callable[[], None]) -> None:
        """
        登记附属数据库或存储资源的关闭回调，在 `close()` 时按后进先出顺序统一释放。
        """
        self._stack.callback(closer)

    def close(self) -> None:
        """
        按后进先出顺序释放所有已登记的附属存储资源，可重复调用。
        """
        if self._closed:
            return
        self._closed = True
        self._stack.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


__all__ = [
    "APPLICATION_ID",
    "BACKTEST_DATABASE_NAME",
    "BACKUP_FORMAT",
    "CONFIG_FORMAT",
    "CONFIG_NAME",
    "DATABASE_NAME",
    "MARKET_HISTORY_DATABASE_NAME",
    "SCHEMA_VERSION",
    "SOURCE_HISTORY_DATABASE_NAME",
    "ConfigValue",
    "SQLiteError",
    "Settings",
    "StorageCluster",
    "WorkbenchDatabase",
]
