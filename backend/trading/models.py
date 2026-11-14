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
    buy_generation: Mapped[int] = mapped_column(Integer, default=0)
    sell_generation: Mapped[int] = mapped_column(Integer, default=0)
    sell_interval_seconds: Mapped[int] = mapped_column(Integer, default=5)
    order_tracking: Mapped[bool] = mapped_column(Boolean, default=True)


class TaskRecord(Base):
    __tablename__ = "tasks"

    operation_id: Mapped[str] = mapped_column(primary_key=True)
    request_id: Mapped[str] = mapped_column(unique=True)
    action: Mapped[str]
    target_id: Mapped[str | None]
    trigger: Mapped[str]
    automation_generation: Mapped[int | None]
    configuration_version: Mapped[int]
    configuration_snapshot: Mapped[str | None]
    requested_date: Mapped[str | None]
    batch_id: Mapped[str | None]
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


class PoolRecord(Base):
    __tablename__ = "pools"

    pool_id: Mapped[str] = mapped_column(primary_key=True)
    version: Mapped[int]
    configuration: Mapped[str]
    saved_at: Mapped[str]


class PoolConfigurationVersion(Base):
    __tablename__ = "pool_configuration_versions"

    pool_id: Mapped[str] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    configuration: Mapped[str]
    saved_at: Mapped[str]


class PoolBatch(Base):
    __tablename__ = "pool_batches"

    pool_id: Mapped[str] = mapped_column(primary_key=True)
    trading_date: Mapped[str] = mapped_column(primary_key=True)
    batch_id: Mapped[str] = mapped_column(unique=True)
    source: Mapped[str]
    configuration_version: Mapped[int]
    fetched_at: Mapped[str]
    candidates: Mapped[str]


class ScreeningRound(Base):
    __tablename__ = "screening_rounds"

    operation_id: Mapped[str] = mapped_column(primary_key=True)
    pool_id: Mapped[str]
    batch_id: Mapped[str]
    trading_date: Mapped[str]
    configuration_version: Mapped[int]
    configuration_snapshot: Mapped[str]
    results: Mapped[str]
    created_at: Mapped[str]


class BuyPlan(Base):
    __tablename__ = "buy_plans"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    operation_id: Mapped[str] = mapped_column(unique=True)
    pool_id: Mapped[str]
    batch_id: Mapped[str]
    screening_operation_id: Mapped[str]
    trading_date: Mapped[str]
    configuration_version: Mapped[int]
    configuration_snapshot: Mapped[str]
    items: Mapped[str]
    created_at: Mapped[str]


class BuyReservation(Base):
    __tablename__ = "buy_reservations"

    reservation_id: Mapped[str] = mapped_column(primary_key=True)
    operation_id: Mapped[str]
    pool_id: Mapped[str]
    stock_code: Mapped[str]
    quantity: Mapped[int]
    principal_yuan: Mapped[str]
    fee_yuan: Mapped[str]
    status: Mapped[str]
    created_at: Mapped[str]


class PoolPositionLedger(Base):
    __tablename__ = "pool_position_ledger"

    pool_id: Mapped[str] = mapped_column(primary_key=True)
    stock_code: Mapped[str] = mapped_column(primary_key=True)
    quantity: Mapped[int]
    principal_yuan: Mapped[str]


class TradeOrder(Base):
    __tablename__ = "trade_orders"

    order_id: Mapped[str] = mapped_column(primary_key=True)
    reservation_id: Mapped[str] = mapped_column(unique=True)
    operation_id: Mapped[str]
    pool_id: Mapped[str]
    stock_code: Mapped[str]
    batch_id: Mapped[str]
    trading_date: Mapped[str]
    configuration_version: Mapped[int]
    configuration_snapshot: Mapped[str]
    side: Mapped[str]
    quantity: Mapped[int]
    price_yuan: Mapped[str]
    status: Mapped[str]
    contract_no: Mapped[str | None]
    possible_send_at: Mapped[str | None]
    cancel_status: Mapped[str]
    filled_quantity: Mapped[int]
    filled_amount_yuan: Mapped[str]
    filled_fee_yuan: Mapped[str]
    message: Mapped[str]
    updated_at: Mapped[str]


class TradeFill(Base):
    __tablename__ = "trade_fills"

    trading_date: Mapped[str] = mapped_column(primary_key=True)
    contract_no: Mapped[str] = mapped_column(primary_key=True)
    trade_id: Mapped[str] = mapped_column(primary_key=True)
    order_id: Mapped[str]
    pool_id: Mapped[str]
    stock_code: Mapped[str]
    side: Mapped[str]
    quantity: Mapped[int]
    amount_yuan: Mapped[str]
    fee_yuan: Mapped[str]


class TradingPause(Base):
    __tablename__ = "trading_pauses"

    scope: Mapped[str] = mapped_column(primary_key=True)
    message: Mapped[str]
    updated_at: Mapped[str]


class PositionLot(Base):
    __tablename__ = "position_lots"

    lot_id: Mapped[str] = mapped_column(primary_key=True)
    pool_id: Mapped[str]
    stock_code: Mapped[str]
    filled_on: Mapped[str]
    quantity: Mapped[int]
    principal_yuan: Mapped[str]
    duration_due: Mapped[bool] = mapped_column(default=False)
    timed_due: Mapped[bool] = mapped_column(default=False)


class SellReservation(Base):
    __tablename__ = "sell_reservations"

    reservation_id: Mapped[str] = mapped_column(primary_key=True)
    operation_id: Mapped[str]
    pool_id: Mapped[str]
    stock_code: Mapped[str]
    quantity: Mapped[int]
    status: Mapped[str]
    allocations: Mapped[str]
    triggers: Mapped[str]
    created_at: Mapped[str]


class AccountHolding(Base):
    __tablename__ = "account_holdings"

    stock_code: Mapped[str] = mapped_column(primary_key=True)
    quantity: Mapped[int]
    sellable_quantity: Mapped[int]
    expected_quantity: Mapped[int]
    external_quantity: Mapped[int]
    fetched_at: Mapped[str]


class AccountEvidenceBoundary(Base):
    __tablename__ = "account_evidence_boundary"

    id: Mapped[int] = mapped_column(primary_key=True)
    history_start: Mapped[str]
    captured_at: Mapped[str]
    trusted: Mapped[bool]
    reflected_fills: Mapped[str]
    unresolved_stocks: Mapped[str] = mapped_column(default="[]")


class ExternalAccountFill(Base):
    __tablename__ = "external_account_fills"

    trading_date: Mapped[str] = mapped_column(primary_key=True)
    contract_no: Mapped[str] = mapped_column(primary_key=True)
    trade_id: Mapped[str] = mapped_column(primary_key=True)
    stock_code: Mapped[str]
    original_order_date: Mapped[str]
    side: Mapped[str]
    quantity: Mapped[int]
    amount_yuan: Mapped[str]
    fee_yuan: Mapped[str]


class SellCheck(Base):
    __tablename__ = "sell_checks"

    operation_id: Mapped[str] = mapped_column(primary_key=True)
    pool_id: Mapped[str]
    items: Mapped[str]
    created_at: Mapped[str]


class ReconciliationRecord(Base):
    __tablename__ = "reconciliation_records"

    request_id: Mapped[str] = mapped_column(primary_key=True)
    order_id: Mapped[str | None]
    scope: Mapped[str]
    evidence: Mapped[str]
    status: Mapped[str]
    message: Mapped[str]
    created_at: Mapped[str]


class RecoveryRecord(Base):
    __tablename__ = "recovery_records"

    recovery_id: Mapped[str] = mapped_column(primary_key=True)
    backup_path: Mapped[str]
    backup_hash: Mapped[str]
    backup_created_at: Mapped[str]
    preserved_backup: Mapped[str]
    differences: Mapped[str]
    status: Mapped[str]
    created_at: Mapped[str]


class AcceptanceEvidence(Base):
    __tablename__ = "acceptance_evidence"

    evidence_id: Mapped[str] = mapped_column(primary_key=True)
    scope: Mapped[str]
    key: Mapped[str]
    item: Mapped[str]
    result: Mapped[str]
    verification: Mapped[str]
    verified_at: Mapped[str]
    version: Mapped[str]
    reference: Mapped[str]
    notes: Mapped[str]
