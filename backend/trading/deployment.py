import sys
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import httpx
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, Engine, create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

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
        self.settings = settings
        self.engine = engine
        self.clock = clock
        self.market_source = market_source or BaoStockSource(engine, clock=clock)
        self.calendar = CalendarService(engine, self.market_source, clock=clock)
        self.history = HistoryService(
            engine, self.calendar, self.market_source, clock=clock
        )
        self.factors = FactorRegistry(settings.data_dir / "factors")
        self.screening = ScreeningService(self.calendar, self.history, self.factors)
        self.pool_source = pool_source or PoolSource(
            settings.source_token, transport=pool_transport
        )
        self.quotes = quote_source or TdxQuoteSource(
            settings.quote_host, settings.quote_port, clock=clock
        )
        self.buying = BuyingService(
            engine,
            self.calendar,
            account_source or PendingAccountSource(),
            self.quotes,
            clock=clock,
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
        self.terminal = terminal or XiadanTerminal(settings.terminal_path)
        self.orders = OrderService(
            engine, self.buying, self.terminal, clock=clock, screening=self.screening
        )
        self.selling = SellingService(engine, self.buying, self.orders)
        self.tasks = TaskService(
            engine,
            status_check=self.refresh_sources,
            pools=self.pools,
            buying=self.buying,
            orders=self.orders,
            selling=self.selling,
            clock=clock,
        )

    def refresh_sources(self) -> None:
        from datetime import timedelta

        today = self.calendar.today()
        self.calendar.calendar(today - timedelta(days=40), today, refresh=True)

    def close(self) -> None:
        self.tasks.close()
        self.market_source.close()
        self.pool_source.close()
        self.quotes.close()
        self.terminal.close()

    def overview(self) -> dict[str, object]:
        with Session(self.engine) as session:
            config = session.get_one(BusinessSettings, 1)
            return {
                "automation": {"buy": config.auto_buy, "sell": config.auto_sell},
                "trading_pauses": self.orders.view()["pauses"],
                "configuration_version": config.version,
                "recent_tasks": [task.model_dump() for task in self.tasks.recent()],
            }

    def status(self) -> dict[str, dict[str, object]]:
        with self.engine.connect() as connection:
            revision = MigrationContext.configure(connection).get_current_revision()
        terminal_present = (
            sys.platform == "win32"
            and self.settings.terminal_path is not None
            and self.settings.terminal_path.is_file()
        )
        terminal_reason = (
            "交易终端已发现，Windows 实机验收尚未完成。"
            if terminal_present
            else "交易终端不可用；仍可管理系统和查看任务。"
        )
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
                "state": "pending",
                "available": False,
                "message": "通达信 TCP 源日期、时刻、价格边界与数据授权尚未验收。",
            },
            "market_data": market_data_status(self.engine, self.clock),
            "trading_pauses": {"items": self.orders.view()["pauses"]},
            "terminal": {
                "state": "unverified" if terminal_present else "unavailable",
                "message": terminal_reason,
            },
            "capabilities": {
                "management": {"available": True, "message": "本机管理可用"},
                "trading": {"available": False, "message": terminal_reason},
                "sources": {
                    "available": False,
                    "message": "选股来源尚未配置及在线验收",
                },
                "markets": {"available": False, "message": "市场能力尚未验收"},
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
    with data_directory_lock(settings) as data_dir:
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
            try:
                yield runtime
            finally:
                runtime.close()
        except SQLAlchemyError:
            raise StartupError(
                "数据库无法读取，请检查完整性、版本和目录权限。"
            ) from None
        finally:
            engine.dispose()


def migrate_database(settings: Settings) -> None:
    with data_directory_lock(settings) as data_dir:
        database_path = data_dir / "trading.sqlite3"
        if not database_path.is_file():
            raise StartupError("数据库尚未初始化，请先执行 trading init。")
        engine = database_engine(data_dir)
        try:
            with engine.begin() as connection:
                config = migration_config(connection)
                current = MigrationContext.configure(connection).get_current_revision()
                scripts = ScriptDirectory.from_config(config)
                if current == scripts.get_current_head():
                    return
                revisions = {r.revision for r in scripts.walk_revisions()}
                if current not in revisions:
                    raise StartupError("数据库版本不受支持，禁止迁移或自动降级。")
                import sqlite3
                from datetime import UTC, datetime

                timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
                backup = data_dir / f"before-migrate-{timestamp}.sqlite3"
                with sqlite3.connect(database_path) as source:
                    with sqlite3.connect(backup) as destination:
                        source.backup(destination)
                command.upgrade(config, "head")
        except (SQLAlchemyError, OSError):
            raise StartupError("数据库迁移失败，请保留原数据及迁移前备份。") from None
        finally:
            engine.dispose()
