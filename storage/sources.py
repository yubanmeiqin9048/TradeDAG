"""
选股来源当日发布进度与完成快照的集中存储定义及类型化访问接口；仅接收受限短事务句柄，不跨外部等待持锁。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from sqlite3 import Connection

from pydantic import TypeAdapter

from app.plugin_api.sources import ObservedMember
from contracts.common import Problem
from contracts.runtime import ReadTx, WriteTx

from .schema import SchemaComponent
from .tx import _read_conn, _write_conn

type PublicationKey = tuple[str, str, str, str]


@dataclass(frozen=True)
class Publication:
    """
    选股来源在单个 `(plugin_id, 配置摘要, 交易日, 策略)` 上的累计观测进度或完成快照。

    完成时分配 `snapshot_id` 并记录提供数据的 `plugin_id`；失败保留已有成员，
    `next_read_at` 限制重试频率，`cutoff` 记录尚未结束的来源发布截止时刻。
    """

    members: tuple[ObservedMember, ...]
    received_at: datetime | None
    next_read_at: datetime
    snapshot_id: str | None = None
    problem: Problem | None = None
    cutoff: datetime | None = None
    plugin_id: str = ""


_PUBLICATION = TypeAdapter(Publication)


def install_sources_tables(conn: Connection) -> None:
    """
    在新工作台初始化事务内创建来源发布进度表，按 `plugin_id + 配置摘要 + 交易日 + 策略` 区分进度与快照。

    :param conn: 初始化事务内的底层 SQLite 连接；本函数不提交事务。
    """
    conn.execute(
        "CREATE TABLE source_publications "
        "(plugin_id TEXT NOT NULL, context TEXT NOT NULL, trading_date TEXT NOT NULL, strategy TEXT NOT NULL, "
        "data TEXT NOT NULL, PRIMARY KEY(plugin_id,context,trading_date,strategy))"
    )


SOURCES_SCHEMA = SchemaComponent(
    name="sources",
    tables=("source_publications",),
    indexes=(),
    install=install_sources_tables,
)


class SourceStore:
    """
    选股来源发布进度与快照的类型化存储接口；仅通过受限短事务句柄访问，不暴露表名、SQL 或底层连接。
    """

    def get_publication(self, tx: ReadTx, key: PublicationKey) -> Publication | None:
        """
        按 `(plugin_id, context, trading_date, strategy)` 读取来源发布进度或完成快照；缺失表示尚未观测。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param key: `(plugin_id, 配置摘要, 交易日 ISO, 策略标识)` 四元组。
        :return: 已保存的发布进度或快照；尚未保存时返回 None。
        """
        row = (
            _read_conn(tx)
            .execute(
                "SELECT data FROM source_publications "
                "WHERE plugin_id=? AND context=? AND trading_date=? AND strategy=?",
                key,
            )
            .fetchone()
        )
        return _PUBLICATION.validate_json(row[0]) if row else None

    def save_publication(self, tx: WriteTx, key: PublicationKey, value: Publication) -> None:
        """
        在调用方写事务中保存或覆盖来源发布进度与完成快照，不提交事务、不接触其他业务域数据。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param key: `(plugin_id, 配置摘要, 交易日 ISO, 策略标识)` 四元组。
        :param value: 待持久化的发布进度或完成快照对象。
        """
        _write_conn(tx).execute(
            "INSERT INTO source_publications VALUES (?,?,?,?,?) "
            "ON CONFLICT(plugin_id,context,trading_date,strategy) DO UPDATE SET data=excluded.data",
            (*key, _PUBLICATION.dump_json(value).decode("utf-8")),
        )

    def list_publications(self, tx: ReadTx) -> tuple[tuple[PublicationKey, Publication], ...]:
        """
        按 `(plugin_id, context, trading_date, strategy)` 升序返回全部已保存的来源发布进度与快照。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :return: `(PublicationKey, Publication)` 二元组序列。
        """
        rows = _read_conn(tx).execute(
            "SELECT plugin_id, context, trading_date, strategy, data "
            "FROM source_publications ORDER BY plugin_id, context, trading_date, strategy"
        )
        return tuple(((row[0], row[1], row[2], row[3]), _PUBLICATION.validate_json(row[4])) for row in rows)
