"""
本机工作台正式装配：一个时钟、一套传输与同一 SQLite 工作单元。
"""

from collections.abc import Callable, Generator
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from sqlite3 import SQLITE_BUSY, SQLITE_LOCKED, Connection, DatabaseError, OperationalError
from threading import Event, Lock, Thread
from typing import Any, Literal, cast

import httpx
from fastapi import Depends, FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.data_directory import DataDirectory
from app.terminal_api.plugin import SystemClock, TerminalPlugin
from app.terminal_plugins import TerminalPlugins
from app.workbench import ProductionFactory, assemble
from contracts.common import Clock, Problem, Rejected
from contracts.errors import StorageUnavailable
from execution_rules import WorkbenchExecution
from execution_rules.api import router as execution_router
from execution_rules.collection import AccountCollection
from execution_rules.store import initialize_schema as execution_schema
from factors.api import create_router as formula_router
from factors.service import FormulaService, initialize_tables
from management.web import mount_web
from management.workbench_admin import router as admin_router
from management.workbench_api import openapi_contract
from management.workbench_events import ChangeFeed
from management.workbench_events import router as events_router
from management.workbench_forms import ServiceStatus
from management.workbench_http import contract_body, local_only
from market.api import router as source_router
from market.market import EltdxMarket
from market.requests import native_client
from market.sources import BEIJING, GushiSources
from portfolio.api import router as ledger_router
from portfolio.ledger import WorkbenchLedger
from portfolio.storage import initialize_schema as ledger_schema
from scheduler.api import router as workflow_router
from scheduler.service import WorkflowService
from scheduler.store import create_tables
from storage.workbench import FormatError, WorkbenchDatabase
from storage.workbench_backups import Backups
from storage.workbench_revisions import install_change_tracking
from storage.workbench_settings import ConnectionId, Settings


def _schema(tx: Connection) -> None:
    initialize_tables(tx)
    create_tables(tx)
    ledger_schema(tx)
    execution_schema(tx)
    tx.execute(
        "CREATE TABLE wb_restore(backup TEXT, command TEXT, destination TEXT NOT NULL, PRIMARY KEY(backup, command))"
    )


def _problem(problem: Problem, status: int) -> JSONResponse:
    return JSONResponse(jsonable_encoder(problem, custom_encoder={Decimal: str}), status_code=status)


@contextmanager
def open_workbench(
    directory: Path,
    *,
    port: int,
    clock: Clock | None = None,
    transport: httpx.BaseTransport | None = None,
    client: Any = None,
    terminal_plugins: tuple[type[TerminalPlugin], ...] | None = None,
    terminal_directory: Path | None = None,
    change_feed: ChangeFeed | None = None,
) -> Generator[FastAPI]:
    """
    仅空目录初始化；在目录独占期间装配真实服务，测试可传入原生传输与时钟。
    """
    clock = clock or SystemClock()
    feed = change_feed if change_feed is not None else ChangeFeed()
    with ExitStack() as stack:
        directory = stack.enter_context(DataDirectory(directory)).path
        stack.callback(feed.close)
        if (directory / "manifest.json").exists():
            raise FormatError("备份不是运行现场，请先隔离恢复")
        if any(directory.iterdir()):
            db = WorkbenchDatabase.open(directory)
            with db.write() as tx:
                install_change_tracking(tx)
        else:
            db = WorkbenchDatabase.initialize(directory, _schema)
        db = replace(db, on_change=feed.publish)
        settings = Settings(db)
        endpoint, token = settings.parameters("gushi")
        server, _ = settings.parameters("eltdx")
        sources = GushiSources(clock, db, token=token, endpoint=endpoint, transport=transport)
        stack.callback(sources.close)
        if client is None:
            client = native_client(server)
            stack.callback(client.close)
        market = EltdxMarket(clock, client=client)
        stack.callback(market.drain)
        plugins = TerminalPlugins(settings, db, clock, plugins=terminal_plugins, directory=terminal_directory)
        terminal = plugins.terminal
        stack.callback(terminal.close)

        def observation(kind: ConnectionId) -> tuple[datetime, bool] | None:
            return {"eltdx": market, "gushi": sources, "xiadan": terminal}[kind].observation

        services = assemble(db, clock, sources, market, terminal, ProductionFactory())
        workflows = cast(WorkflowService, services.workflows)
        execution = cast(WorkbenchExecution, services.execution)
        ledger = cast(WorkbenchLedger, services.ledger)
        formulas = cast(FormulaService, services.formulas)
        collection = AccountCollection(execution, ledger, terminal)
        ledger.invalidate_account = terminal.invalidate_account
        execution.collect_account = collection.collect
        execution.account_submission_check = collection.require_submission
        stack.callback(workflows.close)
        workflows.recover(clock.now().astimezone(BEIJING).date())
        execution.recover()
        stop = Event()

        type Worker = Literal["scheduler", "reconciliation"]
        lock = Lock()
        workers: dict[Worker, ServiceStatus] = {}

        def worker_status() -> tuple[ServiceStatus, ...]:
            with lock:
                result = dict(workers)
            status = result["reconciliation"]
            if status.state not in ("available", "unknown"):
                return tuple(result.values())
            with db.read() as tx:
                row = tx.execute("SELECT checked,reason FROM wb_collection WHERE id=1").fetchone()
                blockers = [r[0] for r in tx.execute("SELECT DISTINCT reason FROM wb_collection_blocker")]
            if blockers or (row and row[1]):
                result["reconciliation"] = ServiceStatus(
                    service="reconciliation",
                    state="limited",
                    reason=(row[1] if row else None) or "；".join(blockers),
                    checked_at=None,
                )
            elif row and row[0]:
                result["reconciliation"] = status.model_copy(
                    update={"state": "available", "reason": None, "checked_at": datetime.fromisoformat(row[0])}
                )
            elif status.state == "available":
                result["reconciliation"] = status.model_copy(
                    update={"state": "unknown", "reason": "等待账户活动采集与核对"}
                )
            return tuple(result.values())

        def run_periodically(
            name: Worker, action: Callable[[], datetime | Literal["idle"] | None], seconds: float, wake: Event
        ) -> None:
            while not stop.is_set():
                wake.wait(seconds)
                wake.clear()
                if stop.is_set():
                    return
                state, reason = "available", None
                checked_at = None
                try:
                    outcome = action()
                    checked_at = outcome if isinstance(outcome, datetime) else None
                    if outcome == "idle":
                        state, reason = "idle", "暂无核对任务"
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
                    workers[name] = ServiceStatus(
                        service=name,
                        state=state,
                        reason=reason,
                        checked_at=checked_at,
                    )
                if state == "failed":
                    return

        def tick() -> datetime:
            now = clock.now()
            workflows.tick(now)
            execution.expire_due_plans(now)
            return now

        def reconcile() -> Literal["idle"] | None:
            with db.read() as tx:
                active = tx.execute(
                    "SELECT 1 FROM wf_workflows WHERE json_extract(data,'$.paused')=0 AND json_extract(data,'$.archived')=0 LIMIT 1"
                ).fetchone()
                pending = tx.execute(
                    "SELECT 1 FROM ex_order WHERE json_extract(body,'$.reconciliation') != 'reconciled' LIMIT 1"
                ).fetchone()
                waiting = tx.execute(
                    "SELECT 1 FROM ex_plan WHERE json_extract(body,'$.status')='authorized' LIMIT 1"
                ).fetchone()
            if not (active or pending or waiting):
                return "idle"
            execution.track_open()
            return None

        for name, action, seconds in (("scheduler", tick, 0.25), ("reconciliation", reconcile, 5.0)):
            with lock:
                workers[name] = ServiceStatus(service=name, state="unknown", reason="尚未执行周期任务", checked_at=None)
            wake = Event()
            if name == "reconciliation":
                execution.notify_authorized_plans = wake.set
            worker = Thread(target=run_periodically, args=(name, action, seconds, wake), name="workbench-" + name)
            worker.start()
            stack.callback(worker.join)
            stack.callback(wake.set)
            stack.callback(stop.set)
        app = FastAPI(dependencies=[Depends(contract_body)], docs_url=None, redoc_url=None)
        app.openapi = openapi_contract
        app.middleware("http")(local_only(port))
        for router in (
            admin_router(
                settings,
                Backups(db, settings),
                market,
                clock,
                observation,
                worker_status,
                plugins,
                collection.reconnect,
            ),
            source_router(sources, clock),
            formula_router(formulas, market, ledger, clock),
            workflow_router(workflows),
            ledger_router(ledger),
            execution_router(execution),
            events_router(feed),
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

        @app.exception_handler(StarletteHTTPException)
        async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
            # 框架在路由与正文解码阶段抛出，默认 {detail} 不符合合同；保留状态码与 Allow 等头。
            problem = (
                Problem("not_found", "接口不存在。")
                if exc.status_code == 404
                else Problem("unsupported", "接口不支持该请求方法")
                if exc.status_code == 405
                else Problem("invalid", "请求正文无法解析")
            )
            response = _problem(problem, exc.status_code)
            response.headers.update(exc.headers or {})
            return response

        mount_web(app, Path(__file__).resolve().parents[1] / "web" / "static")
        yield app
