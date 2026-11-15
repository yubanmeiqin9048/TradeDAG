"""
独立自动授权：确认实际范围，并在可能发送边界使旧授权永久失效。
"""

import hashlib
import json
from collections.abc import Callable
from threading import RLock
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from trading.market_data import Clock, SourceError
from trading.models import (
    BusinessSettings,
    PoolPositionLedger,
    PoolRecord,
    ReconciliationRecord,
    TaskRecord,
    TradingPause,
)


class AutomationChange(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    request_id: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.:-]+$")
    side: Literal["buy", "sell"]
    enabled: bool
    preview_token: str | None = None
    confirmed_pool_ids: list[str] = Field(default_factory=list)


class AutomationSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    sell_interval_seconds: int = Field(ge=1, le=86400)
    order_tracking: bool


class AutomationService:
    def __init__(
        self, engine: Engine, clock: Clock, terminal_ready: Callable[[], bool]
    ) -> None:
        self.engine, self.clock, self.terminal_ready = engine, clock, terminal_ready
        self.lock = RLock()
        self.on_change: Callable[[], None] | None = None

    def view(self) -> dict[str, Any]:
        with Session(self.engine) as session:
            config = session.get_one(BusinessSettings, 1)
            return {
                "buy": config.auto_buy,
                "sell": config.auto_sell,
                "buy_generation": config.buy_generation,
                "sell_generation": config.sell_generation,
                "sell_interval_seconds": config.sell_interval_seconds,
                "order_tracking": config.order_tracking,
            }

    def preview(self, side: Literal["buy", "sell"]) -> dict[str, Any]:
        with self.lock, Session(self.engine) as session:
            config = session.get_one(BusinessSettings, 1)
            pools = []
            blockers = []
            if not self.terminal_ready():
                blockers.append(
                    "终端查询关联尚未通过 Windows 实机验收，不能开启自动交易。"
                )
            for row in session.scalars(select(PoolRecord).order_by(PoolRecord.pool_id)):
                values = json.loads(row.configuration)
                positions = [
                    {"stock_code": lot.stock_code, "quantity": lot.quantity}
                    for lot in session.scalars(
                        select(PoolPositionLedger).where(
                            PoolPositionLedger.pool_id == row.pool_id,
                            PoolPositionLedger.quantity > 0,
                        )
                    )
                ]
                if side == "buy" and not values["polling_enabled"]:
                    continue
                pools.append(
                    {
                        "pool_id": row.pool_id,
                        "version": row.version,
                        "configuration": values,
                        "positions": positions,
                    }
                )
                if side == "buy" and not values.get("buying"):
                    blockers.append(
                        f"{values['name']}：买入金额、分配及费用配置未完成。"
                    )
            if not pools:
                blockers.append("没有适用股池；请先保存配置。")
            pauses = [
                {"scope": row.scope, "message": row.message}
                for row in session.scalars(select(TradingPause))
            ]
            token_data = {
                "side": side,
                "pools": pools,
                "version": config.version,
                "generation": config.buy_generation
                if side == "buy"
                else config.sell_generation,
                "sell_interval_seconds": config.sell_interval_seconds,
                "blockers": blockers,
                "pauses": pauses,
            }
            token = hashlib.sha256(
                json.dumps(token_data, sort_keys=True, ensure_ascii=False).encode()
            ).hexdigest()
            return {
                **token_data,
                "enabled": config.auto_buy if side == "buy" else config.auto_sell,
                "preview_token": token,
                "blockers": blockers,
                "message": (
                    "开启后按当前配置直接检查并可能提交委托；"
                    "关闭不自动撤单，已有委托继续独立跟踪。"
                ),
            }

    def change(self, request: AutomationChange) -> dict[str, Any]:
        payload = request.model_dump_json()
        with self.lock, Session(self.engine) as session:
            previous = session.get(ReconciliationRecord, request.request_id)
            if previous is not None:
                if previous.evidence != payload:
                    raise SourceError(
                        "request_conflict", "该请求标识已有其他自动设置证据。"
                    )
                return {"status": previous.status, "message": previous.message}
            if request.enabled:
                preview = self.preview(request.side)
                if request.preview_token != preview["preview_token"] or sorted(
                    request.confirmed_pool_ids
                ) != sorted(row["pool_id"] for row in preview["pools"]):
                    raise SourceError(
                        "preview_changed", "启用预览或作用范围已变化，请重新预览确认。"
                    )
                if preview["blockers"]:
                    raise SourceError(
                        "automation_blocked", "；".join(preview["blockers"])
                    )
            config = session.get_one(BusinessSettings, 1)
            attr, generation = (
                ("auto_buy", "buy_generation")
                if request.side == "buy"
                else ("auto_sell", "sell_generation")
            )
            if getattr(config, attr) != request.enabled:
                setattr(config, attr, request.enabled)
                setattr(config, generation, getattr(config, generation) + 1)
            message = (
                "自动开关已开启，仅使用本次新授权。"
                if request.enabled
                else "自动开关已关闭；旧排队授权失效，已有委托继续跟踪，不自动撤单。"
            )
            session.add(
                ReconciliationRecord(
                    request_id=request.request_id,
                    order_id=None,
                    scope=f"automation:{request.side}",
                    evidence=payload,
                    status="passed",
                    message=message,
                    created_at=self.clock().isoformat(),
                )
            )
            session.commit()
        if self.on_change is not None:
            self.on_change()
        return {"status": "passed", "message": message}

    def save_settings(self, request: AutomationSettings) -> dict[str, Any]:
        with self.lock, Session(self.engine) as session:
            config = session.get_one(BusinessSettings, 1)
            config.sell_interval_seconds, config.order_tracking = (
                request.sell_interval_seconds,
                request.order_tracking,
            )
            session.commit()
        if self.on_change is not None:
            self.on_change()
        return self.view()

    def authorize(self, session: Session, task: TaskRecord, side: str) -> None:
        if task.trigger != "scheduler":
            return
        config = session.get_one(BusinessSettings, 1)
        session.refresh(config)
        enabled, generation = (
            (config.auto_buy, config.buy_generation)
            if side == "buy"
            else (config.auto_sell, config.sell_generation)
        )
        if not enabled or task.automation_generation != generation:
            raise SourceError(
                "automation_expired",
                "自动开关已关闭或授权代次失效；旧动作结束，不补发。",
            )
