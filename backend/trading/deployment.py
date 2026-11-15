import sys
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from threading import Lock, Thread
from typing import Any

import httpx
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, Engine, create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from trading.acceptance import AcceptanceService
from trading.automation import AutomationService
from trading.backups import (
    check_guard,
    configuration_path,
    configuration_version,
    create_backup,
    database_revision,
    guard_path,
    install_backup,
    write_guard,
)
from trading.baostock import BaoStockSource
from trading.buying import AccountSource, BuyingService, PendingAccountSource
from trading.config import Settings, StartupError
from trading.factors import FactorRegistry, ScreeningService
from trading.market_data import (
    CalendarService,
    Clock,
    HistoryService,
    MarketDataSource,
    market_data_status,
    utc_now,
)
from trading.models import BusinessSettings
from trading.orders import OrderService
from trading.pool_source import PoolSource
from trading.pools import PoolService
from trading.quotes import MonotonicClock, QuoteSource, TdxQuoteSource
from trading.safety import TimeSafety
from trading.scheduler import TradingScheduler
from trading.selling import SellingService
from trading.services import TaskService
from trading.terminal import Terminal, XiadanTerminal


@contextmanager
def data_directory_lock(settings: Settings) -> Generator[Path]:
    data_dir = settings.data_dir.expanduser().resolve()
    program_dir = Path(__file__).resolve().parents[2]
    if data_dir.is_relative_to(program_dir):
        raise StartupError("数据目录必须与程序目录分离，请选择本地独立目录。")
    if str(data_dir).startswith("\\\\"):
        raise StartupError("SQLite 数据目录必须位于本地磁盘，不能使用网络共享。")
    if sys.platform == "win32":
        import ctypes

        if ctypes.windll.kernel32.GetDriveTypeW(data_dir.anchor) == 4:
            raise StartupError("SQLite 数据目录必须位于本地磁盘。")
    elif Path("/proc/mounts").is_file():
        mounts = [
            line.split()
            for line in Path("/proc/mounts").read_text(encoding="utf-8").splitlines()
        ]
        matching = [m for m in mounts if data_dir.is_relative_to(m[1])]
        mount = max(matching, key=lambda m: len(m[1]), default=None)
        if mount and mount[2] in {"nfs", "nfs4", "cifs", "smbfs", "sshfs", "9p"}:
            raise StartupError("SQLite 数据目录必须位于本地磁盘。")
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        lock_file = (data_dir / "core.lock").open("a+b")
    except OSError:
        raise StartupError("数据目录不可写，请检查目录权限。") from None
    try:
        try:
            if sys.platform == "win32":
                import msvcrt

                lock_file.seek(0)
                lock_file.write(b"0")
                lock_file.flush()
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise StartupError(
                "同一数据目录已有核心进程运行，请先停止该进程。"
            ) from None
        yield data_dir
    finally:
        lock_file.close()


def database_engine(data_dir: Path) -> Engine:
    return create_engine(f"sqlite:///{data_dir / 'trading.sqlite3'}")


def migration_config(connection: Connection) -> Config:
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    config.attributes["connection"] = connection
    return config


def initialize_database(settings: Settings) -> None:
    with data_directory_lock(settings) as data_dir:
        check_guard(data_dir)
        if (data_dir / "trading.sqlite3").exists():
            raise StartupError("数据库已存在，初始化不会覆盖数据，请使用显式迁移。")
        engine = database_engine(data_dir)
        try:
            with engine.begin() as connection:
                command.upgrade(migration_config(connection), "head")
        except (SQLAlchemyError, OSError):
            raise StartupError(
                "数据库初始化失败，请保留现场并检查数据目录权限。"
            ) from None
        finally:
            engine.dispose()


class Runtime:
    def __init__(
        self,
        settings: Settings,
        engine: Engine,
        *,
        market_source: MarketDataSource | None = None,
        clock: Clock = utc_now,
        pool_transport: httpx.BaseTransport | None = None,
        account_source: AccountSource | None = None,
        quote_source: QuoteSource | None = None,
        pool_source: PoolSource | None = None,
        monotonic: MonotonicClock | None = None,
        terminal: Terminal | None = None,
    ) -> None:
        self._cleanup_lock = Lock()
        self._closed = False
        self._deferred = False
        self._release_lock: Callable[[], None] | None = None
        self.settings = settings
        self.engine = engine
        self.clock = clock
        self.market_source = market_source or BaoStockSource(engine, clock=clock)
        self.calendar = CalendarService(engine, self.market_source, clock=clock)
        self.safety = TimeSafety(
            engine, self.calendar, clock, monotonic or time.monotonic
        )
        self.history = HistoryService(
            engine, self.calendar, self.market_source, clock=clock
        )
        self.factors = FactorRegistry(settings.data_dir / "factors")
        self.screening = ScreeningService(self.calendar, self.history, self.factors)
        self.pool_source = pool_source or PoolSource(
            settings.source_token, transport=pool_transport
        )
        self.quotes = quote_source or TdxQuoteSource(
            settings.quote_host,
            settings.quote_port,
            clock=clock,
            monotonic=monotonic or time.monotonic,
        )
        self.acceptance = AcceptanceService(
            engine,
            clock,
            simulated_quotes=quote_source is not None
            and not isinstance(quote_source, TdxQuoteSource),
            simulated_terminal=terminal is not None
            and not isinstance(terminal, XiadanTerminal),
        )
        self.terminal = terminal or XiadanTerminal(settings.terminal_path, clock=clock)
        self.buying = BuyingService(
            engine,
            self.calendar,
            account_source
            or (
                self.terminal
                if isinstance(self.terminal, XiadanTerminal)
                else PendingAccountSource()
            ),
            self.quotes,
            clock=clock,
            safety=self.safety,
            acceptance=self.acceptance,
            **({"monotonic": monotonic} if monotonic is not None else {}),
        )
        self.pools = PoolService(
            engine,
            self.calendar,
            self.pool_source,
            clock=clock,
            registry=self.factors,
            screening=self.screening,
            buying=self.buying,
        )
        self.orders = OrderService(
            engine, self.buying, self.terminal, clock=clock, screening=self.screening
        )
        self.automation = AutomationService(
            engine,
            clock,
            lambda: self.acceptance.terminal_ready(
                self.terminal.capabilities().accepted
            ),
        )
        self.orders.automation = self.automation
        self.selling = SellingService(engine, self.buying, self.orders)
        self.tasks = TaskService(
            engine,
            status_check=self.refresh_sources,
            pools=self.pools,
            buying=self.buying,
            orders=self.orders,
            selling=self.selling,
            automation=self.automation,
            clock=clock,
        )

        self.scheduler = TradingScheduler(self.tasks, self.automation, clock)
        self.automation.on_change = self.scheduler.rebuild
        self.pools.on_change = self.scheduler.rebuild

    def refresh_sources(self) -> None:
        from datetime import timedelta

        from trading.market_data import SourceError

        try:
            today = self.calendar.today()
            self.calendar.calendar(today - timedelta(days=40), today, refresh=True)
        finally:
            view = self.orders.view()
            if (
                view["orders"]
                or view["recoveries"]
                or (
                    isinstance(self.terminal, XiadanTerminal)
                    and self.terminal.capabilities().accepted
                )
            ):
                try:
                    self.orders.refresh()
                except SourceError:
                    pass

    def _cleanup(self) -> None:
        with self._cleanup_lock:
            if self._closed:
                return
            self._closed = True
            try:
                self.market_source.close()
                self.pool_source.close()
                self.quotes.close()
                self.terminal.close()
            finally:
                self.engine.dispose()
                if self._release_lock is not None:
                    self._release_lock()

    def close(self, timeout: float = 2.0) -> bool:
        self.scheduler.close()
        if self.tasks.close(timeout):
            self._cleanup()
            return True
        with self._cleanup_lock:
            if not self._deferred:
                self._deferred = True

                def finish() -> None:
                    self.tasks._worker.join()
                    self._cleanup()

                Thread(target=finish, name="trading-cleanup", daemon=True).start()
        return False

    def overview(self) -> dict[str, object]:
        with Session(self.engine) as session:
            config = session.get_one(BusinessSettings, 1)
            return {
                "automation": {"buy": config.auto_buy, "sell": config.auto_sell},
                "trading_pauses": self.orders.view()["pauses"],
                "configuration_version": config.version,
                "recent_tasks": [task.model_dump() for task in self.tasks.recent()],
            }

    def status(self) -> dict[str, Any]:
        with self.engine.connect() as connection:
            revision = MigrationContext.configure(connection).get_current_revision()
        terminal_capability = self.terminal.capabilities()
        terminal_status = (
            self.terminal.status()
            if isinstance(self.terminal, XiadanTerminal)
            else {
                "state": "available" if terminal_capability.accepted else "unavailable",
                "message": terminal_capability.message,
            }
        )
        source_configured = bool(self.settings.source_token.get_secret_value())
        source_accepted = self.acceptance.available("source", "pool")
        terminal_ready = self.acceptance.terminal_ready(terminal_capability.accepted)
        terminal_reason = (
            terminal_capability.message
            if terminal_ready
            else "自动交易待委托、撤单及中断恢复实机核验；账户查询可独立使用。"
            if terminal_capability.accepted
            else terminal_capability.message
        )
        data_status = market_data_status(self.engine, self.clock)
        history_accepted = self.acceptance.available("source", "history")
        calendar_accepted = self.acceptance.available("source", "calendar")
        data_status["acceptance"] = {
            "state": "accepted"
            if history_accepted and calendar_accepted
            else "unverified",
            "available": history_accepted and calendar_accepted,
            "message": "日历与历史来源均已通过在线核验。"
            if history_accepted and calendar_accepted
            else "在线专项记录待补充；实时连接和缓存状态见上方各来源。",
        }
        quotes_accepted = self.acceptance.available("source", "quotes")
        return {
            "configuration": {
                "valid": True,
                "message": "部署配置及数据库版本校验通过。",
            },
            "deployment": {
                "host": self.settings.host,
                "port": self.settings.port,
                "data_dir": str(self.settings.data_dir.expanduser().resolve()),
                "source_credentials_configured": bool(
                    self.settings.source_token.get_secret_value()
                ),
                "schema_revision": revision,
                "workers": 1,
            },
            "factors": {
                "failures": self.factors.failures,
                "directory": str(self.settings.data_dir / "factors"),
                "message": "可信本地代码仅在启动加载；不热加载。",
            },
            "quotes": {
                "state": "accepted" if quotes_accepted else "pending",
                "available": quotes_accepted,
                "message": "通达信来源专项核验通过，提交前仍检查报价有效性。"
                if quotes_accepted
                else "请配置行情服务并核验源时刻、盘口和价格边界。",
            },
            "market_data": data_status,
            "trading_pauses": {"items": self.orders.view()["pauses"]},
            "terminal": terminal_status,
            "acceptance": self.acceptance.view(),
            "capabilities": {
                "management": {"available": True, "message": "本机管理可用"},
                "trading": {
                    "available": terminal_ready,
                    "message": terminal_reason,
                },
                "sources": {
                    "available": source_configured and source_accepted,
                    "message": "选股来源已配置并通过在线核验。"
                    if source_configured and source_accepted
                    else "请在本机配置中填写选股来源凭据。"
                    if not source_configured
                    else "选股来源已配置，等待候选日期和开盘字段在线核验。",
                },
                "markets": {
                    "available": any(
                        row["available"] for row in self.acceptance.view()["markets"]
                    ),
                    "message": "各板块依据独立真实验收证据开放",
                },
            },
        }


@contextmanager
def open_runtime(
    settings: Settings,
    *,
    market_source: MarketDataSource | None = None,
    clock: Clock = utc_now,
    pool_transport: httpx.BaseTransport | None = None,
    account_source: AccountSource | None = None,
    quote_source: QuoteSource | None = None,
    pool_source: PoolSource | None = None,
    monotonic: MonotonicClock | None = None,
    terminal: Terminal | None = None,
) -> Generator[Runtime]:
    ownership = data_directory_lock(settings)
    data_dir = ownership.__enter__()
    runtime: Runtime | None = None
    engine: Engine | None = None
    try:
        check_guard(data_dir)
        configuration_version(configuration_path(settings))
        if not (data_dir / "trading.sqlite3").is_file():
            raise StartupError("数据库尚未初始化，请先执行 trading init。")
        engine = database_engine(data_dir)
        try:
            with engine.connect() as connection:
                config = migration_config(connection)
                current = MigrationContext.configure(connection).get_current_revision()
                expected = ScriptDirectory.from_config(config).get_current_head()
                if current != expected:
                    raise StartupError("数据库版本不兼容，请停机备份并显式执行迁移。")
            with Session(engine) as session:
                config_row = session.get_one(BusinessSettings, 1)
                config_row.buy_generation += 1
                config_row.sell_generation += 1
                config_row.auto_buy = False
                config_row.auto_sell = False
                session.commit()
            runtime = Runtime(
                settings,
                engine,
                market_source=market_source,
                clock=clock,
                pool_transport=pool_transport,
                account_source=account_source,
                quote_source=quote_source,
                pool_source=pool_source,
                monotonic=monotonic,
                terminal=terminal,
            )

            def release_ownership() -> None:
                ownership.__exit__(None, None, None)

            runtime._release_lock = release_ownership
            try:
                yield runtime
            finally:
                runtime.close()
        except SQLAlchemyError:
            raise StartupError(
                "数据库无法读取，请检查完整性、版本和目录权限。"
            ) from None
    finally:
        if runtime is None:
            if engine is not None:
                engine.dispose()
            ownership.__exit__(None, None, None)


def backup_data(settings: Settings) -> Path:
    with data_directory_lock(settings) as data_dir:
        try:
            return create_backup(settings, data_dir)
        except Exception:
            raise StartupError(
                "停机备份失败，原数据未迁移，请检查完整性及目录权限。"
            ) from None


def restore_data(settings: Settings, backup: Path) -> Path:
    with data_directory_lock(settings) as data_dir:
        write_guard(data_dir, "restore", backup)
        try:
            config = Config()
            config.set_main_option(
                "script_location", str(Path(__file__).parent / "migrations")
            )
            expected = ScriptDirectory.from_config(config).get_current_head()
            assert expected is not None
            preserved = install_backup(settings, data_dir, backup, expected)
            guard_path(data_dir).unlink()
            return preserved
        except Exception:
            raise StartupError(
                "恢复失败，请保留当前数据、恢复前副本及维护记录；禁止普通启动。"
            ) from None


def migrate_database(settings: Settings) -> None:
    with data_directory_lock(settings) as data_dir:
        check_guard(data_dir)
        engine = database_engine(data_dir)
        backup: Path | None = None
        try:
            current = database_revision(data_dir / "trading.sqlite3")
            configuration_version(configuration_path(settings))
            with engine.connect() as connection:
                scripts = ScriptDirectory.from_config(migration_config(connection))
                if current == scripts.get_current_head():
                    return
                revisions = {r.revision for r in scripts.walk_revisions()}
                if current not in revisions:
                    raise StartupError("数据库版本不受支持，禁止迁移或自动降级。")
            backup = create_backup(settings, data_dir, prefix="before-migrate")
            write_guard(data_dir, "migrate", backup)
            with engine.begin() as connection:
                command.upgrade(migration_config(connection), "head")
            if (
                database_revision(data_dir / "trading.sqlite3")
                != scripts.get_current_head()
            ):
                raise StartupError("迁移后版本校验失败。")
            guard_path(data_dir).unlink()
        except StartupError:
            raise
        except Exception:
            raise StartupError(
                "数据库迁移失败，请保留原数据、迁移前备份及维护记录。"
            ) from None
        finally:
            engine.dispose()
