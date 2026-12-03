"""
gushi 策略目录、分批发布和当日共享快照。调用者只消费等待或完整名单。
"""

import json
import zlib
from concurrent.futures import Future
from contextlib import suppress
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
from threading import Lock, Thread
from uuid import uuid4

import httpx2

from contracts.common import Clock, Problem, Rejected, Security, market_for
from contracts.data import SourceResult, Strategy
from contracts.runtime import UnitOfWork

from . import source_store
from .requests import Budget
from .source_store import ObservedMember, Publication

BEIJING = timezone(timedelta(hours=8))
STRATEGIES = (
    Strategy("auction_long", "竞价长龙"),
    Strategy("morning_star", "早盘之星"),
    Strategy("auction_alpha", "竞价阿尔法"),
    Strategy("gold_230", "金股230"),
    Strategy("half_past_ten", "十点半"),
)


_MAX_RESPONSE = 8 * 1024 * 1024
_BATCHED = frozenset({"auction_alpha", "auction_long"})
_POLL_SECONDS = 10
_READ_SECONDS = 5


def _response_body(response: httpx2.Response, budget: Budget) -> bytes:
    encoding = response.headers.get("content-encoding", "identity").strip().lower()
    if encoding not in ("gzip", "deflate", "identity"):
        raise ValueError
    if response.is_stream_consumed:
        # 注入的内存传输可返回 httpx2 已完整消费和解码的正文。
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
    # httpx2 的流解码允许缺少压缩尾部，即使刚好能解析出 JSON 也不能作为成功名单。
    for bits in (31,) if encoding == "gzip" else (15, -15):
        decoder = zlib.decompressobj(bits)
        try:
            body = decoder.decompress(wire, _MAX_RESPONSE + 1)
        except zlib.error:
            continue
        if decoder.eof and not decoder.unused_data and len(body) <= _MAX_RESPONSE:
            return body
    raise ValueError


class GushiSources:
    """
    在同一新库保存来源进度，构造不联网；同来源请求共享实际在途调用和原始观测依据。
    """

    def __init__(
        self,
        clock: Clock,
        uow: UnitOfWork,
        *,
        token: str,
        endpoint: str = "https://www.gushi.in/quant_api/v1/",
        transport: httpx2.BaseTransport | None = None,
    ) -> None:
        self.clock = clock
        self._uow = uow
        self._lock = Lock()
        self._active: tuple[tuple[str, str, str], Future[Publication]] | None = None
        self._closed = False
        self._observation: tuple[datetime, bool] | None = None
        self._token = token
        self._endpoint = endpoint.rstrip("/") + "/pools"
        self._transport = transport if transport is not None else httpx2.HTTPTransport(trust_env=False)
        # 来源身份包含连接和凭据，落库仅保存摘要；规则变化须使用新的上下文。
        self._context = sha256(
            json.dumps(
                [self._endpoint, token, "publication/1", sorted(_BATCHED), _POLL_SECONDS, _READ_SECONDS]
            ).encode()
        ).hexdigest()
        with uow.write() as tx:
            source_store.create_tables(tx)

    def strategies(self, deadline: datetime) -> tuple[Strategy, ...]:
        """
        返回支持的策略目录，不把证券清单暴露成来源。
        """
        if self.clock.now() >= deadline:
            raise Rejected(Problem("timeout", "来源目录读取已截止。"))
        return STRATEGIES

    def candidates(self, strategy_id: str, trading_date: date, deadline: datetime) -> SourceResult:
        """
        推进所选来源的一次检查；等待状态不交付部分名单，调用者按返回时间再次检查。
        单个调用者的期限只结束自己的等待，共享传输以来源截止和单次超时为预算。
        """
        if (
            strategy_id not in {s.strategy_id for s in STRATEGIES}
            or trading_date != self.clock.now().astimezone(BEIJING).date()
        ):
            raise Rejected(Problem("invalid", "策略或交易日期无效。"))
        if not self._token:
            raise Rejected(Problem("read_failed", "来源凭据未配置。"))
        now = self.clock.now()
        start = datetime.combine(trading_date, time(9, 27), BEIJING)
        end = datetime.combine(trading_date, time(9, 30), BEIJING)
        publishing = strategy_id in _BATCHED and now < end
        source_end = end if publishing else datetime.combine(trading_date + timedelta(days=1), time(), BEIJING)
        cutoff = min(deadline, source_end)
        if now >= cutoff:
            raise Rejected(Problem("timeout", "来源获取已截止。"))
        key = (self._context, trading_date.isoformat(), strategy_id)
        with self._lock:
            if self._closed:
                raise Rejected(Problem("read_failed", "来源已经关闭。"))
            with self._uow.read() as tx:
                state = source_store.read(tx, key)
            now = self.clock.now()
            if now >= cutoff:
                raise Rejected(Problem("timeout", "来源获取已截止。"))
            if state and state.snapshot_id:
                return self._result(strategy_id, trading_date, cutoff, state)
            if publishing and now < start:
                return SourceResult(strategy_id, trading_date, "pending", (), now, cutoff, min(start, cutoff))
            if self._active is not None:
                active_key, future = self._active
                if active_key != key:
                    # 其他策略占用唯一实际请求槽，稍后重验，不新建后台排队任务。
                    return SourceResult(
                        strategy_id, trading_date, "pending", (), now, cutoff, min(now + timedelta(seconds=0.1), cutoff)
                    )
            elif state and now < state.next_read_at:
                return self._result(strategy_id, trading_date, cutoff, state)
            else:
                future = Future()
                self._active = key, future
                budget = Budget(self.clock, source_end, _READ_SECONDS)
                Thread(target=self._fetch, args=(key, publishing, budget, future), daemon=True).start()
        # 墙钟或单调预算任一到期即结束本调用者，实际在途槽直到原始调用退出才释放。
        waiting = Budget(self.clock, cutoff, (cutoff - self.clock.now()).total_seconds())
        try:
            state = future.result(timeout=min(_READ_SECONDS, waiting.remaining()))
        except TimeoutError:
            waiting.remaining()
            return SourceResult(
                strategy_id,
                trading_date,
                "pending",
                (),
                now,
                cutoff,
                min(self.clock.now() + timedelta(seconds=0.1), cutoff),
            )
        waiting.remaining()
        return self._result(strategy_id, trading_date, cutoff, state)

    def _result(self, strategy: str, day: date, cutoff: datetime, state: Publication) -> SourceResult:
        if self.clock.now() >= cutoff:
            raise Rejected(Problem("timeout", "来源响应晚于本次获取截止。"))
        ready = state.snapshot_id is not None
        return SourceResult(
            strategy,
            day,
            "ready" if ready else "pending",
            tuple(m.security for m in state.members) if ready else (),
            state.received_at or self.clock.now(),
            cutoff,
            None if ready else min(state.next_read_at, cutoff),
            state.snapshot_id,
            state.problem,
            {m.security: m.name for m in state.members if m.name} if ready else {},
        )

    def _fetch(self, key: tuple[str, str, str], publishing: bool, budget: Budget, future: Future[Publication]) -> None:
        try:
            data = None
            problem = None
            try:
                budget.remaining()
                data = self._read(key[2], date.fromisoformat(key[1]), budget)
                budget.remaining()
            except (httpx2.NetworkError, httpx2.TimeoutException, httpx2.RemoteProtocolError, OSError):
                problem = Problem("read_failed", "来源网络读取失败，等待重试。")
            except (KeyError, AttributeError, TypeError, ValueError, httpx2.DecodingError):
                problem = Problem("invalid", "候选响应格式、身份或数量不符，等待重试。")
            except Rejected as exc:
                problem = exc.problem
            now = self.clock.now()
            with self._uow.write() as tx:
                prior = source_store.read(tx, key) or Publication((), None, now)
                if problem is None:
                    try:
                        budget.remaining()
                    except Rejected as exc:
                        problem = exc.problem
                state = replace(prior, next_read_at=now + timedelta(seconds=_POLL_SECONDS), problem=problem)
                if problem is None and data is not None:
                    observed = (
                        {m.security: m.first_seen_at for m in prior.members}
                        if publishing or data.status != "ready"
                        else {}
                    )
                    names = (
                        {m.security: m.name for m in prior.members if m.name}
                        if publishing or data.status != "ready"
                        else {}
                    )
                    for security in data.members:
                        observed.setdefault(security, data.received_at)
                        if security in data.names:
                            names[security] = data.names[security]
                    members = tuple(
                        ObservedMember(sec, at, names.get(sec))
                        for sec, at in sorted(observed.items(), key=lambda m: (m[0].market, m[0].code))
                    )
                    complete = data.status == "ready" and (not publishing or len(set(observed.values())) >= 2)
                    state = replace(
                        state,
                        members=members,
                        received_at=data.received_at,
                        snapshot_id=uuid4().hex if complete else None,
                    )
                source_store.save(tx, key, state)
            with self._lock:
                self._observation = (now, problem is None)
                self._active = None
                future.set_result(state)
        except Exception:  # noqa: BLE001 — 后台边界不泄露传输或存储内容，失败必须唤醒所有等待方。
            with self._lock:
                self._observation = (self.clock.now(), False)
                self._active = None
                future.set_exception(Rejected(Problem("read_failed", "来源进度无法读取或保存。")))

    def _read(self, strategy_id: str, trading_date: date, budget: Budget) -> SourceResult:
        request = httpx2.Request(
            "GET",
            self._endpoint,
            params={"key": self._token, "date": trading_date.isoformat(), "strategy": strategy_id},
            headers={"Accept-Encoding": "gzip, deflate"},
            extensions={"timeout": httpx2.Timeout(budget.remaining()).as_dict()},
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
            securities: dict[Security, str] = {}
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
                securities[Security(market, code)] = row["stock_name"].strip()
            return SourceResult(
                strategy_id,
                trading_date,
                "ready",
                tuple(sorted(securities, key=lambda s: (s.market, s.code))),
                self.clock.now(),
                names=securities,
            )
        finally:
            response.close()

    def close(self) -> None:
        """
        由装配在停止发起读取后关闭传输。
        """
        with self._lock:
            self._closed = True
            active = self._active
        if active:
            with suppress(Rejected):
                active[1].result()
        self._transport.close()

    @property
    def observation(self) -> tuple[datetime, bool] | None:
        """
        返回最近完成的读取时间和结果，未读取时为未知。
        """
        return self._observation
