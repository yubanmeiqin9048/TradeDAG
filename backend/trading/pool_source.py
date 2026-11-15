import logging
import math
import re
from datetime import date
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from trading.market_data import SourceError

BASE_URL = "https://www.gushi.in/quant_api/v1"
SOURCE_OPTIONS = [
    {"key": "auction_long", "name": "竞价多头策略"},
    {"key": "morning_star", "name": "晨星量化"},
    {"key": "auction_alpha", "name": "竞价阿尔法"},
    {"key": "gold_230", "name": "黄金两点半"},
    {"key": "half_past_ten", "name": "十点半"},
]
SourceKey = Literal[
    "auction_long", "morning_star", "auction_alpha", "gold_230", "half_past_ten"
]


class _SourceLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if "www.gushi.in" in record.getMessage():
            record.msg = "选股来源 HTTP 请求（查询参数已隐藏）。"
            record.args = ()
        return True


logging.getLogger("httpx").addFilter(_SourceLogFilter())


class _Stock(BaseModel):
    model_config = ConfigDict(strict=True, hide_input_in_errors=True)

    stock_code: str = Field(pattern=r"^\d{6}$")
    stock_name: str = Field(min_length=1, max_length=100)
    open_price: object = None
    open_rise: object = None


class _Strategy(BaseModel):
    model_config = ConfigDict(strict=True)
    key: str


class _PoolData(BaseModel):
    model_config = ConfigDict(strict=True, hide_input_in_errors=True)

    trading_date: str
    is_today: bool
    strategy: _Strategy
    stock_count: int = Field(ge=0)
    stock_list: list[_Stock]


class _Envelope(BaseModel):
    model_config = ConfigDict(strict=True, hide_input_in_errors=True)
    ok: Literal[True]
    data: _PoolData


def _opening_field(
    value: object, day: str, source: str, now: str, positive: bool
) -> dict[str, object]:
    valid = (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and (not positive or value > 0)
    )
    return {
        "value": value if valid else None,
        "trading_date": day,
        "source": source,
        "fetched_at": now,
        "validity": "semantic_pending" if valid else "missing_or_invalid",
        "unit": "pending",
        "reference": "pending",
        "message": "来源单位与昨收参考价语义待验收。"
        if valid
        else "来源字段缺失或无效。",
    }


class PoolSource:
    def __init__(
        self, token: SecretStr, *, transport: httpx.BaseTransport | None = None
    ) -> None:
        self.token = token
        self.client = httpx.Client(
            base_url=BASE_URL + "/",
            transport=transport,
            timeout=httpx.Timeout(15),
            follow_redirects=False,
            trust_env=False,
        )

    def fetch(self, source: str, day: date, fetched_at: str) -> list[dict[str, object]]:
        if not self.token.get_secret_value():
            raise SourceError(
                "credentials_missing", "选股来源凭据未配置，请检查本机配置。"
            )
        try:
            response = self.client.get(
                "pools",
                params={
                    "key": self.token.get_secret_value(),
                    "date": day.isoformat(),
                    "strategy": source,
                },
            )
            raw = response.json()
            if (
                response.status_code == 404
                and isinstance(raw, dict)
                and raw.get("ok") is False
                and isinstance(raw.get("error"), dict)
                and raw["error"].get("code") == "no_data"
            ):
                raise SourceError(
                    "waiting_publication",
                    "当天完整股池尚未发布，等待后续拉取；不沿用旧结果。",
                )
            if response.status_code != 200:
                raise SourceError(
                    "source_failure", "选股来源请求失败，请检查连接、凭据或额度。"
                )
            data = _Envelope.model_validate(raw).data
            if data.trading_date != day.isoformat():
                raise SourceError(
                    "date_mismatch", "返回日期与本次交易日不符，旧结果不可用于本轮。"
                )
            if data.strategy.key != source or data.stock_count != len(data.stock_list):
                raise SourceError("invalid_response", "股池来源身份或候选数量不符。")
            codes = [item.stock_code for item in data.stock_list]
            if len(set(codes)) != len(codes):
                raise SourceError(
                    "invalid_response", "股池证券身份重复，不能确认完整批次。"
                )
            candidates: list[dict[str, object]] = []
            for index, item in enumerate(data.stock_list):
                if not re.fullmatch(r"[0-9]{6}", item.stock_code):
                    raise SourceError("invalid_response", "股池证券代码无效。")
                candidates.append(
                    {
                        "stock_code": item.stock_code,
                        "stock_name": item.stock_name,
                        "source_order": index + 1,
                        "source": source,
                        "trading_date": day.isoformat(),
                        "fetched_at": fetched_at,
                        "identity_validity": "market_mapping_pending",
                        "open_price": _opening_field(
                            item.open_price, day.isoformat(), source, fetched_at, True
                        ),
                        "open_rise": _opening_field(
                            item.open_rise, day.isoformat(), source, fetched_at, False
                        ),
                    }
                )
            return candidates
        except httpx.TimeoutException:
            raise SourceError(
                "timeout", "选股来源请求超时，请查询任务后重新拉取。"
            ) from None
        except (httpx.HTTPError, ValueError, ValidationError):
            raise SourceError(
                "invalid_response", "选股来源连接或响应无效，未使用返回数据。"
            ) from None

    def close(self) -> None:
        self.client.close()
