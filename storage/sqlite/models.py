"""
新基线唯一的 ORM 实体；不可变合同的固定格式记录仅由仓储转换。
"""

from sqlalchemy import Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """
    仅存储内部使用的实体基类。
    """


class DatabaseIdentity(Base):
    """
    数据库与本机配置的一对一版本和实例身份。
    """

    __tablename__ = "database_identity"
    id: Mapped[int] = mapped_column(primary_key=True)
    format_id: Mapped[str] = mapped_column(String)
    database_version: Mapped[int] = mapped_column(Integer)
    configuration_version: Mapped[int] = mapped_column(Integer)
    instance_id: Mapped[str] = mapped_column(String)


class ConfigurationRecord(Base):
    """
    各股池当前激活配置；旧任务仍持有自己接收时的完整快照。
    """

    __tablename__ = "configurations"
    pool_id: Mapped[str] = mapped_column(primary_key=True)
    payload: Mapped[str] = mapped_column(Text)


class TaskRecord(Base):
    """
    顺序与防重键独立列出，阶段证据按固定新格式原样保存。
    """

    __tablename__ = "tasks"
    sequence: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    request_id: Mapped[str] = mapped_column(String, unique=True)
    operation_id: Mapped[str] = mapped_column(String, unique=True)
    plan_id: Mapped[str | None] = mapped_column(String, unique=True)
    order_id: Mapped[str | None] = mapped_column(String, unique=True)
    payload: Mapped[str] = mapped_column(Text)


class LedgerRecord(Base):
    """
    同一账本包含现金、份额、预占和去重成交，随任务共同提交。
    """

    __tablename__ = "ledger"
    id: Mapped[int] = mapped_column(primary_key=True)
    payload: Mapped[str] = mapped_column(Text)


class RecoveryRecord(Base):
    """
    独立恢复边界、风险观察与核对审计，参与同一交易事务。
    """

    __tablename__ = "recovery"
    id: Mapped[int] = mapped_column(primary_key=True)
    payload: Mapped[str] = mapped_column(Text)


class SchedulerRecord(Base):
    """
    DB11 的独立调度设置、原轮次和时间恢复审计。
    """

    __tablename__ = "scheduler"
    id: Mapped[int] = mapped_column(primary_key=True)
    payload: Mapped[str] = mapped_column(Text)


class PoolDayRecord(Base):
    """
    股池与自然日为唯一键，完整批次及最近尝试共同保存。
    """

    __tablename__ = "pool_days"
    pool_id: Mapped[str] = mapped_column(primary_key=True)
    trading_date: Mapped[str] = mapped_column(primary_key=True)
    payload: Mapped[str] = mapped_column(Text)


class AcceptanceEvidenceRecord(Base):
    """
    不可变独立验收证据，精确实现及适用范围保留在固定类型化映射中。
    """

    __tablename__ = "acceptance_evidence"
    evidence_id: Mapped[str] = mapped_column(primary_key=True)
    payload: Mapped[str] = mapped_column(Text)


class MarketCacheRecord(Base):
    """
    独立行情缓存；类别与完整请求身份为键，实际覆盖及原证据保留在 payload。
    """

    __tablename__ = "market_cache"
    kind: Mapped[str] = mapped_column(primary_key=True)
    cache_key: Mapped[str] = mapped_column(primary_key=True)
    payload: Mapped[str] = mapped_column(Text)


class BaoStockQuotaRecord(Base):
    """
    北京时间自然日请求计数；独立于任务事务，失败请求不回滚占用。
    """

    __tablename__ = "baostock_quota"
    day: Mapped[str] = mapped_column(primary_key=True)
    requests: Mapped[int] = mapped_column(Integer)
