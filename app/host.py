"""
本机工作台正式装配：一个时钟、一套传输与同一 SQLite 工作单元。
"""

import time
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from sqlite3 import SQLITE_BUSY, SQLITE_LOCKED, Connection, DatabaseError, OperationalError
from threading import Event, Lock, Thread
from typing import Any, Literal, cast

import httpx
from fastapi import Depends, FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.data_directory import DataDirectory
from app.workbench import ProductionFactory, assemble
from contracts.common import Clock
from contracts.errors import StorageUnavailable
from contracts.workbench.common import Problem, Rejected
from execution_rules.workbench import WorkbenchExecution
from execution_rules.workbench.api import router as execution_router
from execution_rules.workbench.store import initialize_schema as execution_schema
from execution_rules.workbench.xiadan import FundsControl, WorkbenchWindows, WorkbenchXiadanTerminal
from factors.workbench.api import create_router as formula_router
from factors.workbench.service import FormulaService, initialize_tables
from management.web import mount_web
from management.workbench_admin import router as admin_router
from management.workbench_api import openapi_contract
from management.workbench_forms import ServiceStatus
from management.workbench_http import contract_body, local_only
from market.workbench.api import router as source_router
from market.workbench.market import EltdxMarket
from market.workbench.requests import native_client
from market.workbench.sources import BEIJING, GushiSources
from portfolio.workbench.api import router as ledger_router
from portfolio.workbench.ledger import WorkbenchLedger
from portfolio.workbench.storage import initialize_schema as ledger_schema
from scheduler.workbench.api import router as workflow_router
from scheduler.workbench.service import WorkflowService
from scheduler.workbench.store import create_tables
from storage.workbench import FormatError, WorkbenchDatabase
from storage.workbench_backups import Backups
from storage.workbench_settings import ConnectionId, Settings


class SystemClock:
    """
    生产时钟提供带时区墙钟与单调秒数。
    """

    def now(self) -> datetime:
        """
        读取 UTC 时点。
        """
        return datetime.now(UTC)

    def monotonic(self) -> float:
        """
        读取单调秒数。
        """
        return time.monotonic()


def _schema(tx: Connection) -> None:
    initialize_tables(tx)
    create_tables(tx)
    ledger_schema(tx)
    execution_schema(tx)
    tx.execute(
        "CREATE TABLE wb_restore(backup TEXT, command TEXT, destination TEXT NOT NULL, PRIMARY KEY(backup, command))"
    )


def _problem(problem: Problem, status: int) -> JSONResponse:
    return JSONResponse(jsonable_encoder(problem), status_code=status)


@contextmanager
def open_workbench(
    directory: Path,
    *,
    port: int,
    clock: Clock | None = None,
    transport: httpx.BaseTransport | None = None,
    client: Any = None,
    control: FundsControl | None = None,
) -> Generator[FastAPI]:
    """
    仅空目录初始化；在目录独占期间装配真实服务，测试可传入原生传输与时钟。
    """
    clock = clock or SystemClock()
    with ExitStack() as stack:
        directory = stack.enter_context(DataDirectory(directory)).path
        if (directory / "manifest.json").exists():
            raise FormatError("备份不是运行现场，请先隔离恢复")
        db = (
            WorkbenchDatabase.open(directory)
            if any(directory.iterdir())
            else WorkbenchDatabase.initialize(directory, _schema)
        )
        settings = Settings(db)
        endpoint, token = settings.parameters("gushi")
        server, _ = settings.parameters("eltdx")
        path, account = settings.parameters("xiadan")
        sources = GushiSources(clock, db, token=token, endpoint=endpoint, transport=transport)
        stack.callback(sources.close)
        if client is None:
            client = native_client(server)
            stack.callback(client.close)
        market = EltdxMarket(clock, client=client)
        stack.callback(market.drain)
        windows = control or WorkbenchWindows(Path(path))
        terminal = WorkbenchXiadanTerminal(db, account if path else "", clock, control=windows)
        stack.callback(terminal.close)

        def observation(kind: ConnectionId) -> tuple[datetime, bool] | None:
            return {"eltdx": market, "gushi": sources, "xiadan": terminal}[kind].observation

        services = assemble(db, clock, sources, market, terminal, ProductionFactory())
        workflows = cast(WorkflowService, services.workflows)
        execution = cast(WorkbenchExecution, services.execution)
        ledger = cast(WorkbenchLedger, services.ledger)
        formulas = cast(FormulaService, services.formulas)
        stack.callback(workflows.close)
        workflows.recover(clock.now().astimezone(BEIJING).date())
        execution.recover()
        stop = Event()

        type Worker = Literal["scheduler", "reconciliation"]
        lock = Lock()
        workers: dict[Worker, ServiceStatus] = {}

        def worker_status() -> tuple[ServiceStatus, ...]:
            with lock:
                return tuple(workers.values())

        def run_periodically(name: Worker, action, seconds: float) -> None:
            while not stop.wait(seconds):
                state, reason = "available", None
                try:
                    action()
                except Rejected:
                    state, reason = "limited", "本次动作被拒绝，下周期重新核对"
                except OperationalError as exc:
                    if (getattr(exc, "sqlite_errorcode", 0) & 255) in (SQLITE_BUSY, SQLITE_LOCKED):
                        state, reason = "limited", "数据库暂时被锁，下周期读取最新状态"
                    else:
                        state, reason = "failed", "数据库异常，后台任务已停止，请检查现场"
                except Exception:  # noqa: BLE001 — 后台边界公开故障并停止，不重试不明异常或回显账户信息。
                    state, reason = "failed", "后台任务异常停止，请检查现场"
                with lock:
                    workers[name] = ServiceStatus(service=name, state=state, reason=reason, checked_at=clock.now())
                if state == "failed":
                    return

        def tick() -> None:
            workflows.tick(clock.now())

        for name, action, seconds in (("scheduler", tick, 0.25), ("reconciliation", execution.track_open, 5.0)):
            with lock:
                workers[name] = ServiceStatus(service=name, state="unknown", reason="尚未执行周期任务", checked_at=None)
            worker = Thread(target=run_periodically, args=(name, action, seconds), name="workbench-" + name)
            worker.start()
            stack.callback(worker.join)
            stack.callback(stop.set)
        app = FastAPI(dependencies=[Depends(contract_body)], docs_url=None, redoc_url=None)
        app.openapi = openapi_contract
        app.middleware("http")(local_only(port))
        for router in (
            admin_router(settings, Backups(db, settings), market, clock, observation, worker_status),
            source_router(sources, clock),
            formula_router(formulas, market, ledger, clock),
            workflow_router(workflows),
            ledger_router(ledger),
            execution_router(execution),
        ):
            app.include_router(router)

        @app.exception_handler(Rejected)
        async def rejected(request: Request, exc: Rejected) -> JSONResponse:
            code = exc.problem.code
            status = (
                404
                if code == "not_found"
                else 503
                if code in {"read_failed", "commit_unknown", "timeout"}
                else 422
                if code
                in {
                    "invalid",
                    "unsupported",
                    "insufficient_evidence",
                    "format_mismatch",
                    "missing_input",
                    "warmup_short",
                    "history_short",
                    "division_by_zero",
                    "overflow",
                }
                else 409
            )
            return _problem(exc.problem, status)

        @app.exception_handler(StorageUnavailable)
        async def unavailable(request: Request, exc: StorageUnavailable) -> JSONResponse:
            return _problem(Problem("busy", "隔离目录不能取得本机独占锁"), 409)

        @app.exception_handler(DatabaseError)
        async def database_error(request: Request, exc: DatabaseError) -> JSONResponse:
            problem = (
                Problem("read_failed", "数据库读取失败")
                if request.method == "GET"
                else Problem("commit_unknown", "数据库写入未确认，请按原身份重新核对")
            )
            return _problem(problem, 503)

        @app.exception_handler(OSError)
        async def filesystem_error(request: Request, exc: OSError) -> JSONResponse:
            return _problem(Problem("read_failed", "本机文件操作未完成，请检查现场"), 503)

        @app.exception_handler(RequestValidationError)
        async def invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
            return _problem(Problem("invalid", "请求字段不符合工作台合同"), 422)

        mount_web(app, Path(__file__).resolve().parents[1] / "web" / "static")
        yield app
