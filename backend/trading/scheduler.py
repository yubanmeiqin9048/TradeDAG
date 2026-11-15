"""
APScheduler 3 内存分派计划；仅生成当前未来轮次，业务任务单独持久化。
"""

import hashlib
import json
from datetime import datetime, timedelta
from threading import RLock
from typing import Any

from apscheduler.jobstores.memory import MemoryJobStore
from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy import select
from sqlalchemy.orm import Session

from trading.automation import AutomationService
from trading.market_data import SHANGHAI, Clock
from trading.models import PoolPositionLedger, PoolRecord
from trading.services import OperationRequest, RequestConflict, TaskService


class TradingScheduler:
    def __init__(
        self, tasks: TaskService, automation: AutomationService, clock: Clock
    ) -> None:
        self.tasks, self.automation, self.clock = tasks, automation, clock
        self.lock = RLock()
        self.scheduler = BackgroundScheduler(
            timezone=SHANGHAI, jobstores={"default": MemoryJobStore()}
        )
        self._plans: dict[str, tuple[int, dict[str, Any], datetime]] = {}
        self._day = clock().astimezone(SHANGHAI).date()
        self._sell_next = clock() + timedelta(
            seconds=automation.view()["sell_interval_seconds"]
        )
        self._query_next = clock() + timedelta(seconds=5)
        self._sell_signature: tuple[bool, int, int] | None = None
        self.rebuild()

    @staticmethod
    def _next(now: datetime, config: dict[str, Any]) -> datetime:
        local = now.astimezone(SHANGHAI)
        start = datetime.fromisoformat(
            f"{local.date()}T{config['polling_start']}"
        ).replace(tzinfo=SHANGHAI)
        interval = config["polling_interval_seconds"]
        steps = max(0, int((local - start).total_seconds() // interval) + 1)
        return start + timedelta(seconds=steps * interval)

    def rebuild(self) -> None:
        with self.lock, Session(self.tasks.engine) as session:
            now = self.clock()
            self._day = now.astimezone(SHANGHAI).date()
            self._plans = {}
            for row in session.scalars(select(PoolRecord)):
                config = json.loads(row.configuration)
                if config["polling_enabled"]:
                    self._plans[row.pool_id] = (
                        row.version,
                        config,
                        self._next(now, config),
                    )
            settings = self.automation.view()
            signature = (
                settings["sell"],
                settings["sell_interval_seconds"],
                settings["sell_generation"],
            )
            if signature != self._sell_signature:
                self._sell_next = now + timedelta(
                    seconds=settings["sell_interval_seconds"]
                )
                self._sell_signature = signature

    def start(self) -> None:
        self.scheduler.add_job(
            self.dispatch,
            "interval",
            seconds=1,
            id="dispatch",
            coalesce=True,
            max_instances=1,
            misfire_grace_time=1,
        )
        self.scheduler.start()

    def close(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)

    def dispatch(self) -> None:
        with self.lock:
            now = self.clock().astimezone(SHANGHAI)
            if now.date() != self._day:
                self.rebuild()
                return
            requests = []
            for pool_id, (version, config, scheduled) in sorted(
                self._plans.items(),
                key=lambda item: (item[1][1]["processing_order"], item[0]),
            ):
                if now < scheduled:
                    continue
                self._plans[pool_id] = (version, config, self._next(now, config))
                if (
                    now.strftime("%H:%M:%S") >= config["polling_end"] + ":00"
                    or (now - scheduled).total_seconds() >= 1
                ):
                    continue
                identity = hashlib.sha256(pool_id.encode()).hexdigest()[:16]
                requests.append(
                    OperationRequest(
                        request_id=f"poll:{identity}:{version}:{scheduled:%Y%m%d%H%M%S}",
                        action="pool_poll",
                        target_id=pool_id,
                    )
                )
            settings = self.automation.view()
            if now >= self._sell_next:
                scheduled, self._sell_next = (
                    self._sell_next,
                    now + timedelta(seconds=settings["sell_interval_seconds"]),
                )
                if settings["sell"] and (now - scheduled).total_seconds() < 1:
                    with Session(self.tasks.engine) as session:
                        pools = set(
                            session.scalars(
                                select(PoolPositionLedger.pool_id).where(
                                    PoolPositionLedger.quantity > 0
                                )
                            )
                        )
                        ordered = sorted(
                            session.scalars(
                                select(PoolRecord).where(PoolRecord.pool_id.in_(pools))
                            ),
                            key=lambda row: (
                                json.loads(row.configuration)["processing_order"],
                                row.pool_id,
                            ),
                        )
                        for row in ordered:
                            identity = hashlib.sha256(row.pool_id.encode()).hexdigest()[
                                :16
                            ]
                            requests.append(
                                OperationRequest(
                                    request_id=f"sell:{identity}:{settings['sell_generation']}:{scheduled:%Y%m%d%H%M%S}",
                                    action="sell_check",
                                    target_id=row.pool_id,
                                )
                            )
            if now >= self._query_next:
                scheduled, self._query_next = (
                    self._query_next,
                    now + timedelta(seconds=5),
                )
                if settings["order_tracking"] and (now - scheduled).total_seconds() < 1:
                    requests.append(
                        OperationRequest(
                            request_id=f"query:{scheduled:%Y%m%d%H%M%S}",
                            action="order_query",
                        )
                    )
            try:
                self.tasks.submit_batch(requests, "scheduler")
            except RequestConflict:
                return
