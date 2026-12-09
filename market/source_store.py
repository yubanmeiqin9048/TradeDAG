"""
来源当日发布进度和完成快照；同一工作台共享，短事务不跨网络等待。
"""

from dataclasses import dataclass
from datetime import datetime
from sqlite3 import Connection

from pydantic import TypeAdapter

from contracts.common import Problem
from contracts.runtime import ReadTx, WriteTx
from storage._legacy_bridge import legacy_read_conn, legacy_write_conn

from .source_reader import ObservedMember

type PublicationKey = tuple[str, str, str, str]


@dataclass(frozen=True)
class Publication:
    """
    完成时分配快照身份并记录提供数据的 `plugin_id`；失败保留已有成员，next_read_at 限制重试频率，cutoff 记录尚未结束的来源发布截止时刻。
    """

    members: tuple[ObservedMember, ...]
    received_at: datetime | None
    next_read_at: datetime
    snapshot_id: str | None = None
    problem: Problem | None = None
    cutoff: datetime | None = None
    plugin_id: str = ""


_PUBLICATION = TypeAdapter(Publication)


def create_tables(tx: Connection) -> None:
    """
    在新工作台初始化事务内创建来源进度表，按 `plugin_id + 配置摘要 + 交易日 + 策略` 区分发布进度。
    """
    tx.execute(
        "CREATE TABLE source_publications "
        "(plugin_id TEXT NOT NULL, context TEXT NOT NULL, trading_date TEXT NOT NULL, strategy TEXT NOT NULL, "
        "data TEXT NOT NULL, PRIMARY KEY(plugin_id,context,trading_date,strategy))"
    )


def read(tx: ReadTx, key: PublicationKey) -> Publication | None:
    """
    按 `(plugin_id, context, trading_date, strategy)` 读取发布进度；缺失表示尚未观测。

    :param tx: 当前只读或写事务句柄。
    :param key: `(plugin_id, 配置摘要, 交易日 ISO, 策略标识)` 四元组。
    :return: 已保存的发布进度，或 None。
    """
    row = (
        legacy_read_conn(tx)
        .execute(
            "SELECT data FROM source_publications WHERE plugin_id=? AND context=? AND trading_date=? AND strategy=?",
            key,
        )
        .fetchone()
    )
    return _PUBLICATION.validate_json(row[0]) if row else None


def save(tx: WriteTx, key: PublicationKey, value: Publication) -> None:
    """
    在调用方短事务中保存完整发布进度，不提交、不接触其他业务线表。

    :param tx: 当前写事务句柄。
    :param key: `(plugin_id, 配置摘要, 交易日 ISO, 策略标识)` 四元组。
    :param value: 待保存的发布进度对象。
    """
    legacy_write_conn(tx).execute(
        "INSERT INTO source_publications VALUES (?,?,?,?,?) "
        "ON CONFLICT(plugin_id,context,trading_date,strategy) DO UPDATE SET data=excluded.data",
        (*key, _PUBLICATION.dump_json(value).decode("utf-8")),
    )
