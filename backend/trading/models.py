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
