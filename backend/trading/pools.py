import json
from collections.abc import Callable
from datetime import date
from typing import Any, Literal
from uuid import uuid4

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
    field_validator,
)
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from trading.buying import BudgetConfiguration, BuyingService
from trading.factors import FactorConfiguration, FactorRegistry, ScreeningService
from trading.market_data import CalendarService, Clock, SourceError, utc_now
from trading.models import (
    BusinessSettings,
    PoolBatch,
    PoolConfigurationVersion,
    PoolRecord,
    ScreeningRound,
    SourceState,
    TaskRecord,
)
from trading.pool_source import SOURCE_OPTIONS, PoolSource, SourceKey
from trading.sell_rules import SellConfiguration


class PoolConfiguration(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    name: str = Field(min_length=1, max_length=80)
    source: SourceKey
    processing_order: int = Field(ge=1, le=9999)
    polling_enabled: bool
    polling_start: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    polling_end: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    polling_interval_seconds: int = Field(ge=1, le=86400)
    sort: Literal["source", "open_rise_asc", "open_rise_desc"]

    factors: list[FactorConfiguration] = Field(default_factory=list)
    buying: BudgetConfiguration | None = None
    selling: SellConfiguration | None = None

    @field_validator("factors")
    @classmethod
    def valid_factors(
        cls, value: list[FactorConfiguration], info: ValidationInfo
    ) -> list[FactorConfiguration]:
        if info.context is not None:
            info.context["registry"].validate(value)
        return value

    @field_validator("polling_end")
    @classmethod
    def end_after_start(cls, value: str, info: Any) -> str:
        if "polling_start" in info.data and value <= info.data["polling_start"]:
            raise ValueError("轮询结束时间必须晚于开始时间。")
        return value

    @field_validator("name")
    @classmethod
    def meaningful_name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("股池名称不能为空白。")
        return value


class PoolNotFound(Exception):
    pass


class PoolService:
    def __init__(
        self,
        engine: Engine,
        calendar: CalendarService,
        source: PoolSource,
        *,
        clock: Clock = utc_now,
        registry: FactorRegistry | None = None,
        screening: ScreeningService | None = None,
        buying: BuyingService | None = None,
    ) -> None:
        self.engine = engine
        self.calendar = calendar
        self.source = source
        self.clock = clock
        self.registry = registry or FactorRegistry()
        self.screening = screening
        self.buying = buying
        self.on_change: Callable[[], None] | None = None

    def save(self, pool_id: str, values: dict[str, Any]) -> dict[str, Any]:
        config = PoolConfiguration.model_validate(
            values, context={"registry": self.registry}
        )
        payload = config.model_dump_json(exclude_defaults=True)
        now = self.clock().isoformat()
        with Session(self.engine) as session:
            settings = session.get_one(BusinessSettings, 1)
            settings.version += 1
            version = settings.version
            session.merge(
                PoolRecord(
                    pool_id=pool_id,
                    version=version,
                    configuration=payload,
                    saved_at=now,
                )
            )
            session.add(
                PoolConfigurationVersion(
                    pool_id=pool_id,
                    version=version,
                    configuration=payload,
                    saved_at=now,
                )
            )
            session.commit()
        if self.on_change is not None:
            self.on_change()
        return self.get(pool_id)

    def list(self) -> dict[str, Any]:
        with Session(self.engine) as session:
            rows = list(
                session.scalars(select(PoolRecord).order_by(PoolRecord.pool_id))
            )
            ids = sorted(
                rows, key=lambda row: json.loads(row.configuration)["processing_order"]
            )
            return {
                "pools": [self.get(row.pool_id) for row in ids],
                "sources": SOURCE_OPTIONS,
                "factors": self.registry.catalog(),
                "factor_failures": self.registry.failures,
            }

    def get(self, pool_id: str) -> dict[str, Any]:
        with Session(self.engine) as session:
            pool = session.get(PoolRecord, pool_id)
            if pool is None:
                raise PoolNotFound("股池不存在，请先保存配置。")
            config = json.loads(pool.configuration)
            configuration_errors = []
            try:
                PoolConfiguration.model_validate(
                    config, context={"registry": self.registry}
                )
            except ValidationError as exc:
                configuration_errors = [
                    ".".join(map(str, error["loc"])) for error in exc.errors()
                ]
            batch = session.scalar(
                select(PoolBatch)
                .where(PoolBatch.pool_id == pool_id)
                .order_by(PoolBatch.trading_date.desc())
                .limit(1)
            )
            screening = session.scalar(
                select(ScreeningRound)
                .where(ScreeningRound.pool_id == pool_id)
                .order_by(
                    ScreeningRound.created_at.desc(),
                    ScreeningRound.configuration_version.desc(),
                )
                .limit(1)
            )
            state = session.get(SourceState, f"pool:{pool_id}")
            tasks = list(
                session.scalars(
                    select(TaskRecord)
                    .where(TaskRecord.target_id == pool_id)
                    .order_by(TaskRecord.created_at.desc())
                    .limit(20)
                )
            )
            from trading.services import TaskProgress

            return {
                **(self.buying.view(pool_id, config) if self.buying else {}),
                "pool_id": pool_id,
                "configuration_errors": configuration_errors,
                "screening": {
                    "operation_id": screening.operation_id,
                    "batch_id": screening.batch_id,
                    "trading_date": screening.trading_date,
                    "configuration_version": screening.configuration_version,
                    "configuration_snapshot": json.loads(
                        screening.configuration_snapshot
                    ),
                    "results": json.loads(screening.results),
                    "created_at": screening.created_at,
                }
                if screening
                else None,
                "configuration": config,
                "version": pool.version,
                "saved_at": pool.saved_at,
                "effective_from": "后续轮次使用此版本；已接收的任务继续使用原版本。",
                "batch": self._batch_view(batch, config["sort"]) if batch else None,
                "stale": bool(
                    batch
                    and (
                        batch.trading_date != self.calendar.today().isoformat()
                        or batch.source != config["source"]
                        or (state and state.error_code)
                    )
                ),
                "last_success": state.last_success if state else None,
                "last_attempt": state.last_attempt if state else None,
                "error_code": state.error_code if state else None,
                "message": state.message if state else "尚未拉取当天候选。",
                "tasks": [
                    TaskProgress.model_validate(task).model_dump() for task in tasks
                ],
                "versions": [
                    {
                        "version": row.version,
                        "saved_at": row.saved_at,
                        "configuration": json.loads(row.configuration),
                    }
                    for row in session.scalars(
                        select(PoolConfigurationVersion)
                        .where(PoolConfigurationVersion.pool_id == pool_id)
                        .order_by(PoolConfigurationVersion.version.desc())
                    )
                ],
            }

    @staticmethod
    def _batch_view(batch: PoolBatch, sort: str) -> dict[str, Any]:
        candidates = json.loads(batch.candidates)
        for candidate in candidates:
            missing = candidate["open_rise"]["value"] is None
            candidate["sort_block_reason"] = (
                "开盘涨幅缺失或无效，本轮无法排序。"
                if sort != "source" and missing
                else None
            )
            candidate["trade_block_reason"] = (
                "来源单位、参考价语义与证券市场映射尚未验收。"
            )
        if sort != "source":
            candidates.sort(
                key=lambda item: (
                    item["open_rise"]["value"] is None,
                    (item["open_rise"]["value"] or 0)
                    * (-1 if sort == "open_rise_desc" else 1),
                )
            )
        return {
            "batch_id": batch.batch_id,
            "trading_date": batch.trading_date,
            "requested_date": batch.trading_date,
            "source": batch.source,
            "configuration_version": batch.configuration_version,
            "fetched_at": batch.fetched_at,
            "date_validation": "valid",
            "candidates": candidates,
        }

    def capture(self, session: Session, pool_id: str | None) -> tuple[int, str | None]:
        pool = session.get(PoolRecord, pool_id) if pool_id else None
        return (
            (pool.version, pool.configuration)
            if pool
            else (session.get_one(BusinessSettings, 1).version, None)
        )

    def execute(self, task: TaskRecord) -> None:
        if task.configuration_snapshot is None or task.target_id is None:
            task.status = "blocked"
            task.error_code = "pool_not_configured"
            task.message = "请先选择股池并保存完整配置。"
            return
        config = PoolConfiguration.model_validate_json(task.configuration_snapshot)
        now = self.clock().isoformat()
        with Session(self.engine) as session:
            state = session.get(SourceState, f"pool:{task.target_id}")
            if state is None:
                state = SourceState(
                    name=f"pool:{task.target_id}", message="", conflict=False
                )
                session.add(state)
            state.last_attempt = now
            session.commit()
            try:
                trading_date = self.calendar.current_trading_date()
                if trading_date.state != "valid" or trading_date.day is None:
                    raise SourceError(trading_date.state, trading_date.message)
                if task.requested_date != trading_date.day.isoformat():
                    raise SourceError(
                        "date_mismatch",
                        "任务请求日期已不是本次交易日，请新建当天请求。",
                    )
                day = date.fromisoformat(task.requested_date)
                batch = session.get(PoolBatch, (task.target_id, task.requested_date))
                if batch is not None and batch.source != config.source:
                    raise SourceError(
                        "batch_source_conflict",
                        "当天完整批次已来自其他来源；保留原批次，新来源用于后续交易日。",
                    )
                session.commit()
                candidates = self.source.fetch(config.source, day, now)
                if self.calendar.today() != day:
                    raise SourceError(
                        "date_mismatch",
                        "来源响应到达时已跨日，旧日期结果不可用于本轮。",
                    )
                if batch is not None:
                    old_identity = [
                        (item["stock_code"], item["stock_name"])
                        for item in json.loads(batch.candidates)
                    ]
                    new_identity = [
                        (item["stock_code"], item["stock_name"]) for item in candidates
                    ]
                    if old_identity != new_identity:
                        raise SourceError(
                            "batch_conflict",
                            "当天完整候选与已保存批次不符，保留原批次并等待核对。",
                        )
                else:
                    batch = PoolBatch(
                        pool_id=task.target_id,
                        trading_date=task.requested_date,
                        batch_id=str(uuid4()),
                        source=config.source,
                        configuration_version=task.configuration_version,
                        fetched_at=now,
                        candidates=json.dumps(candidates, ensure_ascii=False),
                    )
                    session.add(batch)
                task.batch_id = batch.batch_id
                task.status = "completed"
                task.message = (
                    "当天完整股池日期校验通过，已保存批次；来源语义与市场映射仍待验收。"
                )
                state.last_success = now
                state.error_code = None
                state.message = task.message
            except SourceError as exc:
                task.status = (
                    "waiting" if exc.code == "waiting_publication" else "blocked"
                )
                task.error_code = exc.code
                task.message = str(exc)
                state.error_code = exc.code
                state.message = str(exc)
            session.commit()

    def execute_screen(self, task: TaskRecord) -> None:
        try:
            if (
                task.configuration_snapshot is None
                or task.target_id is None
                or self.screening is None
            ):
                raise SourceError("pool_not_configured", "请先保存股池配置。")
            config = PoolConfiguration.model_validate_json(
                task.configuration_snapshot, context={"registry": self.registry}
            )
            current = self.calendar.current_trading_date()
            if current.state != "valid" or current.day is None:
                raise SourceError(current.state, current.message)
            if task.requested_date != current.day.isoformat():
                raise SourceError("date_mismatch", "筛选请求已跨日，请新建当天请求。")
            with Session(self.engine) as session:
                batch = session.get(PoolBatch, (task.target_id, task.requested_date))
                state = session.get(SourceState, f"pool:{task.target_id}")
                if (
                    batch is None
                    or batch.source != config.source
                    or (state and state.error_code)
                ):
                    raise SourceError(
                        "batch_unavailable", "当天有效候选批次不可用，请先重新拉取。"
                    )
                results = self.screening.screen(
                    json.loads(batch.candidates), config.factors, current.day
                )
                if self.calendar.today() != current.day:
                    raise SourceError(
                        "date_mismatch", "筛选完成时已跨日，结果不可用于本轮。"
                    )
                session.add(
                    ScreeningRound(
                        operation_id=task.operation_id,
                        pool_id=task.target_id,
                        batch_id=batch.batch_id,
                        trading_date=task.requested_date,
                        configuration_version=task.configuration_version,
                        configuration_snapshot=task.configuration_snapshot,
                        results=json.dumps(results, ensure_ascii=False),
                        created_at=self.clock().isoformat(),
                    )
                )
                session.commit()
                task.batch_id = batch.batch_id
            task.status = "completed"
            task.message = "筛选完成并保存逐项解释；来源、市场和终端准入仍独立校验。"
        except ValidationError:
            task.status = "blocked"
            task.error_code = "factor_configuration_invalid"
            task.message = (
                "本轮引用的因子配置无效或加载失败，阻止本股池买入；"
                "其他股池和卖出检查不受此错误影响。"
            )
        except SourceError as exc:
            task.status = "blocked"
            task.error_code = exc.code
            task.message = str(exc)
