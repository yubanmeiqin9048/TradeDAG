"""
本机工作台正式装配：一个时钟、一套传输与同一 SQLite 工作单元。
"""

from collections.abc import Callable, Generator
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from sqlite3 import SQLITE_BUSY, SQLITE_LOCKED, Connection, OperationalError
from threading import Event, Lock, Thread
from typing import Any, Literal

import httpx2
from fastapi import FastAPI

from app.data_directory import DataDirectory
from app.terminal_api.plugin import SystemClock, TerminalPlugin
from app.terminal_plugins import TerminalPlugins
from app.workbench import assemble
from contracts.common import Clock, Rejected
from execution_rules.store import initialize_schema as execution_schema
from factors.service import initialize_tables
from management.web import mount_web
from management.workbench_api import create_app
from management.workbench_events import ChangeFeed
from management.workbench_forms import ServiceStatus
from market import source_store
from market.market import EltdxMarket
from market.requests import native_client
from market.sources import GushiSources
from portfolio.storage import initialize_schema as ledger_schema
from scheduler.store import create_tables
from storage.workbench import FormatError, WorkbenchDatabase
from storage.workbench_backups import Backups
from storage.workbench_revisions import install_change_tracking
from storage.workbench_settings import DEFAULTS, ConnectionId, Settings


def _schema(tx: Connection) -> None:
    initialize_tables(tx)
    create_tables(tx)
    ledger_schema(tx)
    execution_schema(tx)
    source_store.create_tables(tx)
    install_change_tracking(tx)


@contextmanager
def open_workbench(
    directory: Path,
    *,
    port: int,
    clock: Clock | None = None,
    transport: httpx2.BaseTransport | None = None,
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
            return {"eltdx": market, "gushi": sources}[kind].observation

        services = assemble(db, clock, sources, market, terminal)
        workflows, execution = services.workflows, services.execution
        ledger, formulas, collection = services.ledger, services.formulas, services.collection
        stack.callback(workflows.close)
        workflows.recover()
        execution.recover()
        stop = Event()
        reconciliation_wake = Event()

        type Worker = Literal["scheduler", "reconciliation"]
        lock = Lock()
        workers: dict[Worker, ServiceStatus] = {}

        def worker_status() -> tuple[ServiceStatus, ...]:
            with lock:
                result = dict(workers)
            status = result["reconciliation"]
            if status.state == "failed":
                return tuple(result.values())
            with db.read() as tx:
                row = tx.execute("SELECT checked,reason FROM wb_collection WHERE id=1").fetchone()
                blockers = [r[0] for r in tx.execute("SELECT DISTINCT reason FROM wb_collection_blocker")]
            wait_reason = collection.basis_wait_reason(clock.now())
            if blockers or wait_reason or (row and row[1]):
                result["reconciliation"] = ServiceStatus(
                    service="reconciliation",
                    state="limited",
                    reason=(row[1] if row else None) or "；".join(blockers) or wait_reason,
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
            if collection.lifecycle_due(now) or execution.resource_retry_due(now):
                reconciliation_wake.set()
            workflows.tick(now)
            execution.expire_due_plans(now)
            return now

        def reconcile() -> Literal["idle"] | None:
            if collection.run_lifecycle(clock.now()) is not None:
                return None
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
                resource_rejection = tx.execute(
                    "SELECT 1 FROM ex_resource_rejection WHERE state='pending' LIMIT 1"
                ).fetchone()
            if not (active or pending or waiting or resource_rejection):
                return "idle"
            execution.track_open(collect=bool(active or pending) and not execution.resource_retry_due(clock.now()))
            return None

        for name, action, seconds in (("scheduler", tick, 0.25), ("reconciliation", reconcile, 5.0)):
            with lock:
                workers[name] = ServiceStatus(service=name, state="unknown", reason="尚未执行周期任务", checked_at=None)
            wake = reconciliation_wake if name == "reconciliation" else Event()
            if name == "reconciliation":
                execution.notify_authorized_plans = wake.set
                wake.set()
            worker = Thread(target=run_periodically, args=(name, action, seconds, wake), name="workbench-" + name)
            worker.start()
            stack.callback(worker.join)
            stack.callback(wake.set)
            stack.callback(stop.set)
        app = create_app(
            workflows=workflows,
            formulas=formulas,
            ledger=ledger,
            execution=execution,
            sources=sources,
            market=market,
            settings=settings,
            backups=Backups(db, settings),
            calendar=market,
            clock=clock,
            terminal=plugins,
            feed=feed,
            active_connections={name: settings.parameters(name) for name in DEFAULTS},
            observation=observation,
            worker_status=worker_status,
            reconcile=collection.reconnect,
            port=port,
        )
        mount_web(app, Path(__file__).resolve().parents[1] / "web" / "static")
        yield app
