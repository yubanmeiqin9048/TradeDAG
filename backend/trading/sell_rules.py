"""
每股池独立的可选卖出条件。
"""

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from trading.market_data import SHANGHAI
from trading.phases import trading_phase


class TimedSell(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    trading_days: int = Field(ge=0, le=9999)
    submit_time: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")

    @model_validator(mode="after")
    def valid_time(self) -> "TimedSell":
        moment = datetime.fromisoformat(f"2000-01-01T{self.submit_time}").replace(
            tzinfo=SHANGHAI
        )
        if not trading_phase(moment).can_send:
            raise ValueError("定时卖出时刻必须在允许提交的 09:15 至 15:00 之前。")
        return self


class SellConfiguration(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    take_profit_pct: Decimal | None = Field(default=None, gt=0, le=10000)
    stop_loss_pct: Decimal | None = Field(default=None, gt=0, le=100)
    max_holding_days: int | None = Field(default=None, ge=1, le=9999)
    timed: TimedSell | None = None
    sell_slippage_pct: Decimal = Field(default=Decimal(0), ge=0, le=100)
    auction_discount_pct: Decimal | None = Field(default=None, ge=0, lt=100)
