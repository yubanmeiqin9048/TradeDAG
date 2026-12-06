"""
Gushi 原始选股来源读取：只负责策略目录、HTTP 协议校验与 09:27-09:30 分批发布窗口判断，不接触数据库。
"""

import json
from datetime import date, datetime, time, timedelta, timezone

import httpx2

from contracts.common import Clock, Problem, Rejected, Security, market_for

from .source_reader import ObservedMember, SourceObservation, SourceStrategy

_BEIJING = timezone(timedelta(hours=8))

STRATEGIES = (
    SourceStrategy("auction_long", "竞价长龙"),
    SourceStrategy("morning_star", "早盘之星"),
    SourceStrategy("auction_alpha", "竞价阿尔法"),
    SourceStrategy("gold_230", "金股230"),
    SourceStrategy("half_past_ten", "十点半"),
)

BATCHED_STRATEGIES = frozenset({"auction_alpha", "auction_long"})
POLL_SECONDS = 10
READ_SECONDS = 5


class GushiSourceReader:
    """
    Gushi 外部接口的原始观测读取实现；构造不联网，不持有事务工作单元或持久化状态。
    """

    def __init__(
        self,
        clock: Clock,
        *,
        token: str,
        endpoint: str = "https://www.gushi.in/quant_api/v1/",
        transport: httpx2.BaseTransport | None = None,
    ) -> None:
        """
        构造 Gushi 原始读取器，仅保存配置与传输层。

        :param clock: 墙钟与单调时钟。
        :param token: Gushi 接口访问凭据；空字符串仅允许查询目录，读取候选时拒绝。
        :param endpoint: Gushi 接口根地址。
        :param transport: 可选自定义 httpx2 传输层，供测试注入内存替身。
        """
        self.clock = clock
        self._token = token
        self._endpoint = endpoint.rstrip("/") + "/pools"
        self._transport = transport if transport is not None else httpx2.HTTPTransport(trust_env=False)

    def strategies(self) -> tuple[SourceStrategy, ...]:
        """
        返回 Gushi 支持的外部策略目录；目录为常量，不发起网络请求。

        :return: 外部策略目录元组。
        """
        return STRATEGIES

    def read(
        self,
        strategy_id: str,
        trading_date: date,
        deadline: datetime,
        *,
        observed: tuple[ObservedMember, ...] = (),
    ) -> SourceObservation:
        """
        向 Gushi 读取一次指定策略与交易日的候选观测，并按分批发布窗口规则判断完整性。

        :param strategy_id: Gushi 策略标识。
        :param trading_date: 本次交易日（北京时间自然日）。
        :param deadline: 宿主允许本次共享读取的最晚截止时刻。
        :param observed: 宿主已累计的先前观测成员，用于 09:27-09:30 分批策略统计来源观测批次。
        :return: 明确区分 complete、pending 与 failed 的单次观测结果。
        :raises Rejected: 未配置凭据或策略标识未知时抛出终止拒绝。
        """
        if strategy_id not in {s.strategy_id for s in STRATEGIES}:
            raise Rejected(Problem("invalid", "策略或交易日期无效。"))
        if not self._token:
            raise Rejected(Problem("read_failed", "来源凭据未配置。"))
        started_at = self.clock.now()
        window_start = datetime.combine(trading_date, time(9, 27), _BEIJING)
        window_end = datetime.combine(trading_date, time(9, 30), _BEIJING)
        publishing = strategy_id in BATCHED_STRATEGIES and started_at < window_end
        cutoff = window_end if publishing else None
        effective_deadline = min(deadline, window_end) if publishing else deadline
        if publishing and started_at < window_start:
            return SourceObservation("pending", next_check_at=window_start, cutoff=cutoff)
        remaining = min(float(READ_SECONDS), (effective_deadline - started_at).total_seconds())
        if remaining <= 0:
            return SourceObservation(
                "failed",
                problem=Problem("timeout", "数据读取已截止。"),
                next_check_at=started_at + timedelta(seconds=POLL_SECONDS),
                cutoff=cutoff,
            )
        return self._fetch_once(strategy_id, trading_date, remaining, publishing, cutoff, observed)

    def _fetch_once(
        self,
        strategy_id: str,
        trading_date: date,
        timeout_seconds: float,
        publishing: bool,
        cutoff: datetime | None,
        observed: tuple[ObservedMember, ...],
    ) -> SourceObservation:
        request = httpx2.Request(
            "GET",
            self._endpoint,
            params={"key": self._token, "date": trading_date.isoformat(), "strategy": strategy_id},
            headers={"Accept-Encoding": "gzip, deflate"},
            extensions={"timeout": httpx2.Timeout(timeout_seconds).as_dict()},
        )
        try:
            response = self._transport.handle_request(request)
        except (httpx2.NetworkError, httpx2.TimeoutException, httpx2.RemoteProtocolError, OSError):
            return SourceObservation(
                "failed",
                problem=Problem("read_failed", "来源网络读取失败，等待重试。"),
                next_check_at=self.clock.now() + timedelta(seconds=POLL_SECONDS),
                cutoff=cutoff,
            )
        try:
            if response.status_code not in (200, 404):
                return SourceObservation(
                    "failed",
                    problem=Problem("read_failed", "来源拒绝请求或服务不可用。"),
                    next_check_at=self.clock.now() + timedelta(seconds=POLL_SECONDS),
                    cutoff=cutoff,
                )
            raw = json.loads(response.read())
            if response.status_code == 404 and raw.get("ok") is False and raw["error"]["code"] == "no_data":
                now = self.clock.now()
                return SourceObservation(
                    "pending",
                    members=(),
                    received_at=now,
                    next_check_at=now + timedelta(seconds=POLL_SECONDS),
                    cutoff=cutoff,
                    replace=False,
                )
            if response.status_code != 200 or raw["ok"] is not True:
                raise ValueError
            data = raw["data"]
            rows = data["stock_list"]
            if data["trading_date"] != trading_date.isoformat():
                raise ValueError
            securities: dict[Security, str] = {}
            for row in rows:
                code = row["stock_code"]
                if (market := market_for(code)) is None:
                    raise ValueError
                securities[Security(market, code)] = row["stock_name"].strip()
        except (httpx2.NetworkError, httpx2.TimeoutException, httpx2.RemoteProtocolError, OSError):
            return SourceObservation(
                "failed",
                problem=Problem("read_failed", "来源网络读取失败，等待重试。"),
                next_check_at=self.clock.now() + timedelta(seconds=POLL_SECONDS),
                cutoff=cutoff,
            )
        except (KeyError, AttributeError, TypeError, ValueError, httpx2.DecodingError):
            return SourceObservation(
                "failed",
                problem=Problem("invalid", "候选响应格式、身份或数量不符，等待重试。"),
                next_check_at=self.clock.now() + timedelta(seconds=POLL_SECONDS),
                cutoff=cutoff,
            )
        finally:
            response.close()
        now = self.clock.now()
        ordered = tuple(sorted(securities, key=lambda sec: (sec.market, sec.code)))
        if publishing:
            seen = {member.security: member.first_seen_at for member in observed}
            for security in ordered:
                seen.setdefault(security, now)
            complete = len(set(seen.values())) >= 2
            return SourceObservation(
                "complete" if complete else "pending",
                members=ordered,
                names=securities,
                received_at=now,
                next_check_at=None if complete else now + timedelta(seconds=POLL_SECONDS),
                cutoff=cutoff,
                replace=False,
            )
        return SourceObservation(
            "complete",
            members=ordered,
            names=securities,
            received_at=now,
            cutoff=None,
            replace=True,
        )

    def close(self) -> None:
        """
        关闭底层 HTTP 传输层资源。
        """
        self._transport.close()
