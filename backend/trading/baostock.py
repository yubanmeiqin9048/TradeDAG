import contextlib
import importlib
import io
import re
import socket
import time
import zlib
from collections.abc import Callable
from datetime import date
from threading import RLock
from typing import Protocol

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from trading.market_data import (
    SHANGHAI,
    CalendarSession,
    Clock,
    SourceError,
    utc_now,
)
from trading.models import SourceQuota

HISTORY_FIELDS = (
    "date,code,open,high,low,close,preclose,volume,amount,adjustflag,tradestatus,pctChg"
)
_SDK_LOCK = RLock()


class BaoStockTransport(Protocol):
    def connect(self, deadline: float) -> None: ...
    def exchange(self, message: str, deadline: float) -> str: ...
    def close(self) -> None: ...


class SocketConnection(Protocol):
    def settimeout(self, value: float, /) -> None: ...
    def send(self, data: bytes, /) -> int: ...
    def recv(self, size: int, /) -> bytes: ...
    def close(self) -> None: ...


def connect_socket(timeout: float) -> SocketConnection:
    return socket.create_connection(("public-api.baostock.com", 10030), timeout=timeout)


class BoundedBaoStockTransport:
    def __init__(
        self,
        *,
        connector: Callable[[float], SocketConnection] = connect_socket,
        monotonic: Callable[[], float] = time.monotonic,
        max_bytes: int = 8 * 1024 * 1024,
    ) -> None:
        self.connector = connector
        self.monotonic = monotonic
        self.max_bytes = max_bytes
        self.connection: SocketConnection | None = None

    def _remaining(self, deadline: float) -> float:
        remaining = deadline - self.monotonic()
        if remaining <= 0:
            raise SourceError("timeout", "BaoStock 请求超过总超时限制。")
        return remaining

    def connect(self, deadline: float) -> None:
        self.close()
        try:
            self.connection = self.connector(self._remaining(deadline))
            self._remaining(deadline)
        except (OSError, SourceError):
            self.close()
            raise SourceError("timeout", "BaoStock 连接失败或超时。") from None

    def exchange(self, message: str, deadline: float) -> str:
        connection = self.connection
        if connection is None:
            raise SourceError("source_failure", "BaoStock 连接不可用。")
        try:
            pending = (message + "\n").encode("utf-8")
            while pending:
                connection.settimeout(self._remaining(deadline))
                sent = connection.send(pending)
                if sent <= 0:
                    raise SourceError("source_failure", "BaoStock 发送中途断开。")
                pending = pending[sent:]
            frame = bytearray()
            marker = b"<![CDATA[]]>\n"
            target: int | None = None
            compressed = False
            length = 0
            while target is None or len(frame) < target:
                connection.settimeout(self._remaining(deadline))
                chunk = connection.recv(
                    min(8192, (target - len(frame)) if target else 21 - len(frame))
                )
                self._remaining(deadline)
                if not chunk:
                    raise SourceError("source_failure", "BaoStock 响应中途断开。")
                frame.extend(chunk)
                if target is None and len(frame) >= 21:
                    header = bytes(frame[:21]).decode("ascii").split("\1")
                    if (
                        len(header) != 3
                        or header[0] not in {"00.9.10", "00.9.40"}
                        or not header[2].isdigit()
                    ):
                        raise ValueError
                    length = int(header[2])
                    if length <= 0 or length > self.max_bytes:
                        raise ValueError
                    compressed = header[1] in {"96", "99", "9B", "9D"}
                    target = 21 + length + len(marker)
            # 0.9.10 未压缩响应在正文长度之外追加分隔符和 CRC32。
            for _ in range(11):
                if bytes(frame[-len(marker) :]) == marker:
                    break
                connection.settimeout(self._remaining(deadline))
                chunk = connection.recv(1)
                if not chunk:
                    raise ValueError
                frame.extend(chunk)
            if bytes(frame[-len(marker) :]) != marker:
                raise ValueError
            checksum = bytes(frame[21 + length : -len(marker)])
            if checksum and (
                not re.fullmatch(rb"\x01[0-9]{1,10}", checksum)
                or int(checksum[1:]) != zlib.crc32(bytes(frame[: 21 + length]))
            ):
                raise ValueError
            body = bytes(frame[21 : 21 + length])
            if compressed:
                decoder = zlib.decompressobj()
                body = decoder.decompress(body, self.max_bytes + 1)
                if not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
                    raise ValueError
            if len(body) > self.max_bytes:
                raise ValueError
            return (
                bytes(frame[:21]).decode("ascii")
                + body.decode("utf-8").rstrip("\n")
                + "\n"
            )
        except SourceError:
            self.close()
            raise
        except TimeoutError:
            self.close()
            raise SourceError("timeout", "BaoStock 请求超过总超时限制。") from None
        except (OSError, ValueError, UnicodeError, zlib.error):
            self.close()
            raise SourceError(
                "invalid_response", "BaoStock 响应不完整或格式无效。"
            ) from None

    def close(self) -> None:
        if self.connection is not None:
            self.connection.close()
            self.connection = None


class BaoStockSource:
    def __init__(
        self,
        engine: Engine,
        *,
        transport: BaoStockTransport | None = None,
        clock: Clock = utc_now,
        monotonic: Callable[[], float] = time.monotonic,
        timeout: float = 15,
    ) -> None:
        self.engine = engine
        self.transport = transport or BoundedBaoStockTransport(monotonic=monotonic)
        self.clock = clock
        self.monotonic = monotonic
        self.timeout = timeout
        self._logged_in = False
        self._deadline = 0.0

    def _send(self, message: str) -> str:
        if self.monotonic() >= self._deadline:
            raise SourceError("timeout", "BaoStock 请求超过总超时限制。")
        with Session(self.engine) as session:
            day = self.clock().astimezone(SHANGHAI).date().isoformat()
            quota = session.get(SourceQuota, day)
            if quota is None:
                quota = SourceQuota(day=day, requests=0)
                session.add(quota)
            if quota.requests >= 50000:
                raise SourceError(
                    "quota_exhausted", "BaoStock 今日 50000 次请求额度已耗尽。"
                )
            quota.requests += 1
            session.commit()
        response = self.transport.exchange(message, self._deadline)
        if not response:
            raise SourceError("source_failure", "BaoStock 响应为空，完整读取失败。")
        return response

    def _query(self, method: str, *args: str, **kwargs: str) -> list[dict[str, str]]:
        with _SDK_LOCK:
            sdk = importlib.import_module("baostock")
            wire = importlib.import_module("baostock.util.socketutil")
            context = importlib.import_module("baostock.common.context")
            previous_send = wire.send_msg
            previous_connect = wire.SocketUtil.connect
            setattr(wire, "send_msg", self._send)
            setattr(
                wire.SocketUtil,
                "connect",
                lambda _instance, _key: self.transport.connect(self._deadline),
            )
            setattr(context, "user_id", "anonymous")
            self._deadline = self.monotonic() + self.timeout
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    if not self._logged_in:
                        login = sdk.login()
                        if login.error_code != "0":
                            raise SourceError("source_failure", "BaoStock 登录失败。")
                        self._logged_in = True
                    result = getattr(sdk, method)(*args, **kwargs)
                    rows: list[dict[str, str]] = []
                    if result.error_code != "0":
                        raise SourceError("source_failure", "BaoStock 来源查询失败。")
                    fields = list(result.fields)
                    if not fields or len(fields) != len(set(fields)):
                        raise ValueError
                    page = 1
                    while result.next():
                        if result.error_code != "0" or int(result.cur_page_num) not in {
                            page,
                            page + 1,
                        }:
                            raise ValueError
                        page = int(result.cur_page_num)
                        values = result.get_row_data()
                        if len(values) != len(fields) or len(rows) >= 1000000:
                            raise ValueError
                        rows.append(dict(zip(fields, values, strict=True)))
                        if self.monotonic() >= self._deadline:
                            raise SourceError(
                                "timeout", "BaoStock 请求超过总超时限制。"
                            )
                    if result.error_code != "0":
                        raise SourceError(
                            "source_failure", "BaoStock 翻页失败，已丢弃未完成响应。"
                        )
                    return rows
            except SourceError:
                self.close()
                raise
            except Exception:
                self.close()
                raise SourceError(
                    "invalid_response", "BaoStock 响应格式无效，已丢弃未完成响应。"
                ) from None
            finally:
                setattr(wire, "send_msg", previous_send)
                setattr(wire.SocketUtil, "connect", previous_connect)
                for name in ("user_id", "default_socket"):
                    if hasattr(context, name):
                        delattr(context, name)

    def query_trade_dates(self, start: date, end: date) -> list[CalendarSession]:
        rows = self._query(
            "query_trade_dates", start_date=start.isoformat(), end_date=end.isoformat()
        )
        try:
            sessions = []
            for row in rows:
                if set(row) != {"calendar_date", "is_trading_day"} or row[
                    "is_trading_day"
                ] not in {"0", "1"}:
                    raise ValueError
                sessions.append(
                    CalendarSession(
                        date.fromisoformat(row["calendar_date"]),
                        row["is_trading_day"] == "1",
                    )
                )
            if [item.day for item in sessions] != sorted(
                {item.day for item in sessions}
            ):
                raise ValueError
            return sessions
        except (ValueError, KeyError):
            raise SourceError(
                "invalid_response", "BaoStock 日历字段或日期无效。"
            ) from None

    def query_history(self, code: str, start: date, end: date) -> list[dict[str, str]]:
        if not re.fullmatch(r"(?:sh|sz|bj)\.\d{6}", code):
            raise ValueError("证券代码须使用 sh.600000、sz.000001 或 bj.920000 格式。")
        return self._query(
            "query_history_k_data_plus",
            code,
            HISTORY_FIELDS,
            start_date=start.isoformat(),
            end_date=end.isoformat(),
            frequency="d",
            adjustflag="3",
        )

    def close(self) -> None:
        with _SDK_LOCK:
            self.transport.close()
            self._logged_in = False
