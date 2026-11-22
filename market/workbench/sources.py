"""
gushi 五个外部策略的原生目录及一次发布读取。轮次的轮询与去重由调用方持有。
"""

import json
import zlib
from datetime import date, datetime, timedelta, timezone
from typing import Literal

import httpx

from contracts.common import Clock
from contracts.workbench.common import Problem, Rejected, Security
from contracts.workbench.data import SourceResult, Strategy

from .requests import Budget, RequestSlot

BEIJING = timezone(timedelta(hours=8))
STRATEGIES = (
    Strategy("auction_long", "竞价长龙"),
    Strategy("morning_star", "早盘之星"),
    Strategy("auction_alpha", "竞价阿尔法"),
    Strategy("gold_230", "金股230"),
    Strategy("half_past_ten", "十点半"),
)


_MAX_RESPONSE = 8 * 1024 * 1024


def _response_body(response: httpx.Response, budget: Budget) -> bytes:
    encoding = response.headers.get("content-encoding", "identity").strip().lower()
    if encoding not in ("gzip", "deflate", "identity"):
        raise ValueError
    if response.is_stream_consumed:
        # 注入的内存传输可返回 httpx 已完整消费和解码的正文。
        if len(response.content) > _MAX_RESPONSE:
            raise ValueError
        return response.content
    wire = bytearray()
    for chunk in response.iter_raw():
        budget.remaining()
        if len(wire) + len(chunk) > _MAX_RESPONSE:
            raise ValueError
        wire.extend(chunk)
    if encoding == "identity":
        return bytes(wire)
    # httpx 的流解码允许缺少压缩尾部，即使刚好能解析出 JSON 也不能作为成功名单。
    for bits in (31,) if encoding == "gzip" else (15, -15):
        decoder = zlib.decompressobj(bits)
        try:
            body = decoder.decompress(wire, _MAX_RESPONSE + 1)
        except zlib.error:
            continue
        if decoder.eof and not decoder.unused_data and len(body) <= _MAX_RESPONSE:
            return body
    raise ValueError


def market_for(code: str) -> Literal["SH", "SZ"] | None:
    """
    识别范围内的沪深普通 A 股，不把存托凭证或基金按股票单位换算。
    """
    if isinstance(code, str) and len(code) == 6 and code.isascii() and code.isdigit():
        if code.startswith(("600", "601", "603", "605", "688")):
            return "SH"
        if code.startswith(("000", "001", "002", "003", "300", "301")):
            return "SZ"
    return None


class GushiSources:
    """
    接受配置的 API 根地址和凭据，构造不联网；每次 candidates 只消费本次响应。
    """

    def __init__(
        self,
        clock: Clock,
        *,
        token: str,
        endpoint: str = "https://www.gushi.in/quant_api/v1/",
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.clock = clock
        self._slot = RequestSlot(clock)
        self._token = token
        self._endpoint = endpoint.rstrip("/") + "/pools"
        self._transport = transport if transport is not None else httpx.HTTPTransport(trust_env=False)

    def strategies(self, deadline: datetime) -> tuple[Strategy, ...]:
        """
        返回支持的策略目录，不把证券清单暴露成来源。
        """
        if self.clock.now() >= deadline:
            raise Rejected(Problem("timeout", "来源目录读取已截止。"))
        return STRATEGIES

    def candidates(self, strategy_id: str, trading_date: date, deadline: datetime) -> SourceResult:
        """
        校验日期、身份、完整数量与证券范围后才交付名单；合法空不会继续等待。
        """
        if (
            strategy_id not in {s.strategy_id for s in STRATEGIES}
            or trading_date != self.clock.now().astimezone(BEIJING).date()
        ):
            raise Rejected(Problem("invalid", "策略或交易日期无效。"))
        if not self._token:
            raise Rejected(Problem("read_failed", "来源凭据未配置。"))

        def read(budget: Budget) -> SourceResult:
            try:
                return budget.read(lambda: self._read(strategy_id, trading_date, budget))
            except (KeyError, AttributeError, TypeError, ValueError, httpx.DecodingError):
                raise Rejected(Problem("invalid", "候选响应格式、身份或数量不符。")) from None

        return self._slot.run(deadline, read)

    def _read(self, strategy_id: str, trading_date: date, budget: Budget) -> SourceResult:
        request = httpx.Request(
            "GET",
            self._endpoint,
            params={"key": self._token, "date": trading_date.isoformat(), "strategy": strategy_id},
            headers={"Accept-Encoding": "gzip, deflate"},
            extensions={"timeout": httpx.Timeout(budget.remaining()).as_dict()},
        )
        response = self._transport.handle_request(request)
        try:
            if response.status_code not in (200, 404):
                raise Rejected(Problem("read_failed", "来源拒绝请求或服务不可用。"))
            raw = json.loads(_response_body(response, budget))
            if trading_date != self.clock.now().astimezone(BEIJING).date():
                raise Rejected(Problem("expired", "来源响应已跨交易日期。"))
            if response.status_code == 404 and raw.get("ok") is False and raw["error"]["code"] == "no_data":
                return SourceResult(strategy_id, trading_date, "pending", (), self.clock.now())
            if response.status_code != 200 or raw["ok"] is not True:
                raise ValueError
            data = raw["data"]
            rows = data["stock_list"]
            if (
                data["trading_date"] != trading_date.isoformat()
                or data["is_today"] is not True
                or data["strategy"]["key"] != strategy_id
                or not isinstance(rows, list)
                or type(data["stock_count"]) is not int
                or data["stock_count"] != len(rows)
            ):
                raise ValueError
            securities = set()
            for row in rows:
                code = row["stock_code"]
                market = market_for(code)
                if (
                    market is None
                    or row.get("exchange", market) != market
                    or not isinstance(row["stock_name"], str)
                    or not row["stock_name"].strip()
                ):
                    raise ValueError
                securities.add(Security(market, code))
            return SourceResult(
                strategy_id,
                trading_date,
                "ready",
                tuple(sorted(securities, key=lambda s: (s.market, s.code))),
                self.clock.now(),
            )
        finally:
            response.close()

    def close(self) -> None:
        """
        由装配在停止发起读取后关闭传输。
        """
        self._slot.drain()
        self._transport.close()

    @property
    def observation(self) -> tuple[datetime, bool] | None:
        """
        返回最近完成的读取时间和结果，未读取时为未知。
        """
        return self._slot.observation
