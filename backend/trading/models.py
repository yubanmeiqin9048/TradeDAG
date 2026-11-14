from sqlalchemy import Boolean, Integer
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class BusinessSettings(Base):
    __tablename__ = "business_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    auto_buy: Mapped[bool] = mapped_column(Boolean, default=False)
    auto_sell: Mapped[bool] = mapped_column(Boolean, default=False)


class TaskRecord(Base):
    __tablename__ = "tasks"

    operation_id: Mapped[str] = mapped_column(primary_key=True)
    request_id: Mapped[str] = mapped_column(unique=True)
    action: Mapped[str]
    target_id: Mapped[str | None]
    trigger: Mapped[str]
    configuration_version: Mapped[int]
    status: Mapped[str]
    error_code: Mapped[str | None]
    message: Mapped[str]
    created_at: Mapped[str]
    updated_at: Mapped[str]


class CalendarCache(Base):
    __tablename__ = "calendar_cache"

    day: Mapped[str] = mapped_column(primary_key=True)
    is_trading_day: Mapped[bool]
    source: Mapped[str]
    fetched_at: Mapped[str]


class SourceState(Base):
    __tablename__ = "source_states"

    name: Mapped[str] = mapped_column(primary_key=True)
    last_attempt: Mapped[str | None]
    last_success: Mapped[str | None]
    error_code: Mapped[str | None]
    message: Mapped[str]
    conflict: Mapped[bool] = mapped_column(default=False)


class SourceQuota(Base):
    __tablename__ = "source_quota"

    day: Mapped[str] = mapped_column(primary_key=True)
    requests: Mapped[int]


class HistoryCache(Base):
    __tablename__ = "history_cache"

    code: Mapped[str] = mapped_column(primary_key=True)
    day: Mapped[str] = mapped_column(primary_key=True)
    payload: Mapped[str]
    source: Mapped[str]
    fetched_at: Mapped[str]
