"""
现有 gushi.in 五来源的 HTTP 适配、响应校验及错误脱敏。
"""

import logging
import re
from dataclasses import dataclass, field
from datetime import date
from math import isfinite
from typing import Literal
from uuid import uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from contracts.common import Clock, Exchange, Security, current_deadline
from contracts.configuration import ConfigurationSnapshot
from contracts.pools import BatchStatus, Candidate, CandidateBatch
from pools.config import SOURCE_IDS

BASE_URL = "https://www.gushi.in/quant_api/v1/"


@dataclass(frozen=True)
class SourceConfiguration:
    """
    本机实现配置，凭据不进入业务快照或对象回显；超时以秒计。
    """

    token: str = field(repr=False)
    timeout_seconds: float = 15

    def __post_init__(self) -> None:
        if (
            not isinstance(self.token, str)
            or type(self.timeout_seconds) not in (int, float)
            or not isfinite(self.timeout_seconds)
            or self.timeout_seconds <= 0
        ):
            raise ValueError("选股来源凭据类型或总时间预算无效。")


class _SourceLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if "gushi.in" in record.getMessage():
            record.msg = "选股来源 HTTP 请求（查询参数已隐藏）。"
            record.args = ()
        return True


class _Stock(BaseModel):
    model_config = ConfigDict(strict=True, hide_input_in_errors=True)

    stock_code: str = Field(pattern=r"^[0-9]{6}$", description="保留前导零的六位证券代码")
    stock_name: str = Field(min_length=1, max_length=100, description="来源证券名称")
    exchange: Literal["SH", "SZ", "BJ"] | None = Field(default=None, description="来源显式交易所，缺失时仅作未确认映射")


class _Strategy(BaseModel):
    model_config = ConfigDict(strict=True, hide_input_in_errors=True)

    key: str = Field(description="来源选择标识")


class _PoolData(BaseModel):
    model_config = ConfigDict(strict=True, hide_input_in_errors=True)

    trading_date: str = Field(description="候选实际交易日期")
    is_today: bool = Field(description="来源声明是否为当日结果，仍须独立核验日期")
    strategy: _Strategy = Field(description="返回来源身份")
    stock_count: int = Field(ge=0, description="完整候选数量")
    stock_list: list[_Stock] = Field(description="保留来源顺序的完整候选")


class _Envelope(BaseModel):
    model_config = ConfigDict(strict=True, hide_input_in_errors=True)

    ok: Literal[True] = Field(description="来源请求成功标记")
    data: _PoolData = Field(description="完整候选结果")


def _security(stock: _Stock) -> Security:
    if not re.fullmatch(r"[0-9]{6}", stock.stock_code):
        raise ValueError
    if stock.exchange is not None:
        exchange = Exchange(stock.exchange)
    elif stock.stock_code.startswith(("00", "30")):
        exchange = Exchange.SZ
    elif stock.stock_code.startswith(("60", "68")):
        exchange = Exchange.SH
    elif stock.stock_code.startswith(("43", "83", "87", "92")):
        exchange = Exchange.BJ
    else:
        raise ValueError
    # 来源或代码映射均未证明普通股票身份，必须由后续市场证据确认。
    return Security(exchange, stock.stock_code, False, "选股来源市场映射待核验，普通股票身份尚未确认。")


class PoolSource:
    """
    构造仅创建 HTTP 客户端，显式 acquire 才发起请求；close 由装配负责。
    """

    def __init__(
        self, configuration: SourceConfiguration, clock: Clock, *, transport: httpx.BaseTransport | None = None
    ) -> None:
        self._configuration = configuration
        self._clock = clock
        logging.getLogger("httpx").addFilter(_SourceLogFilter())
        self._client = httpx.Client(
            base_url=BASE_URL,
            transport=transport,
            timeout=httpx.Timeout(configuration.timeout_seconds),
            follow_redirects=False,
            trust_env=False,
        )

    def acquire(self, snapshot: ConfigurationSnapshot, trading_date: date) -> CandidateBatch:
        """
        请求固定来源及日期；待发布、失败和合法空结果独立返回，不暴露底层异常或凭据。
        """
        status, reason, candidates = BatchStatus.FAILED, "选股来源连接或响应无效，未使用返回数据。", ()
        if not self._configuration.token:
            reason = "选股来源凭据未配置，请检查本机配置。"
        elif snapshot.source_id not in SOURCE_IDS:
            reason = "选股来源标识无效。"
        else:
            try:
                deadline = current_deadline(self._clock, self._configuration.timeout_seconds)
                deadline.check(self._clock)
                response = self._client.get(
                    "pools",
                    params={
                        "key": self._configuration.token,
                        "date": trading_date.isoformat(),
                        "strategy": snapshot.source_id,
                    },
                    timeout=deadline.remaining(self._clock),
                )
                deadline.check(self._clock)
                raw = response.json()
                if (
                    response.status_code == 404
                    and isinstance(raw, dict)
                    and raw.get("ok") is False
                    and isinstance(raw.get("error"), dict)
                    and raw["error"].get("code") == "no_data"
                ):
                    status, reason = BatchStatus.PENDING, "当天完整股池尚未发布，等待后续拉取。"
                elif response.status_code != 200:
                    reason = "选股来源请求失败，请检查连接、凭据或额度。"
                else:
                    data = _Envelope.model_validate(raw).data
                    if data.trading_date != trading_date.isoformat() or not data.is_today:
                        reason = "返回日期与本次交易日不符，旧结果不可用于本轮。"
                    elif data.strategy.key != snapshot.source_id or data.stock_count != len(data.stock_list):
                        reason = "股池来源身份或候选数量不符。"
                    else:
                        candidates = tuple(
                            Candidate(_security(stock), index + 1, stock.stock_name)
                            for index, stock in enumerate(data.stock_list)
                        )
                        identities = {(item.security.exchange, item.security.code) for item in candidates}
                        if len(identities) != len(candidates):
                            raise ValueError
                        status, reason = BatchStatus.VALID, "当天完整候选日期校验通过；证券身份仍待核验。"
            except (httpx.TimeoutException, TimeoutError):
                reason = "选股来源请求超时，请查询任务后重新拉取。"
            except (httpx.HTTPError, ValueError, ValidationError):
                reason = "选股来源连接或响应无效，未使用返回数据。"
        return CandidateBatch(
            str(uuid4()),
            snapshot.pool_id,
            snapshot.source_id,
            trading_date,
            self._clock.now(),
            candidates if status == BatchStatus.VALID else (),
            status,
            reason,
        )

    def close(self) -> None:
        """
        释放 HTTP 客户端，调用方应先等待所有请求结束。
        """
        self._client.close()
