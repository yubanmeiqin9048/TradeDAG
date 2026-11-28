"""
来源当日发布进度和完成快照；同一工作台共享，短事务不跨网络等待。
"""

from dataclasses import dataclass
from datetime import datetime
from sqlite3 import Connection

from pydantic import TypeAdapter

from contracts.common import Problem, Security


@dataclass(frozen=True)
class ObservedMember:
    """
    来源累计的一只证券及其最初成功接收时刻；重复读取不改写首次时间。
    """

    security: Security
    first_seen_at: datetime
    name: str | None = None


@dataclass(frozen=True)
class Publication:
    """
    完成时分配快照身份；失败保留已有成员，next_read_at 限制重试频率。
    """

    members: tuple[ObservedMember, ...]
    received_at: datetime | None
    next_read_at: datetime
    snapshot_id: str | None = None
    problem: Problem | None = None


_PUBLICATION = TypeAdapter(Publication)


def create_tables(tx: Connection) -> None:
    """
    在已验证的新格式库幂等建立来源表，供新建或已有工作台启用共享进度。
    """
    tx.execute(
        "CREATE TABLE IF NOT EXISTS source_publications "
        "(context TEXT, trading_date TEXT, strategy TEXT, data TEXT NOT NULL, "
        "PRIMARY KEY(context,trading_date,strategy))"
    )


def read(tx: Connection, key: tuple[str, str, str]) -> Publication | None:
    """
    只读取当前来源上下文和日期的进度；缺失表示尚未观测。
    """
    row = tx.execute(
        "SELECT data FROM source_publications WHERE context=? AND trading_date=? AND strategy=?", key
    ).fetchone()
    return _PUBLICATION.validate_json(row[0]) if row else None


def save(tx: Connection, key: tuple[str, str, str], value: Publication) -> None:
    """
    在调用方短事务中保存完整进度，不提交、不接触其他业务线表。
    """
    tx.execute(
        "INSERT INTO source_publications VALUES (?,?,?,?) "
        "ON CONFLICT(context,trading_date,strategy) DO UPDATE SET data=excluded.data",
        (*key, _PUBLICATION.dump_json(value).decode("utf-8")),
    )
