"""
依据 rustdx_new 的 MIT 协议资料独立实现通达信 TCP 报价；准入仍需独立证据。
"""

import socket
import struct
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from threading import Lock
from typing import Literal, Protocol

from trading.market_data import Clock, SourceError, utc_now

Board = Literal["main", "chinext", "star", "beijing"]
MonotonicClock = Callable[[], float]


def stock_board(code: str) -> Board:
    if len(code) != 6 or not code.isascii() or not code.isdigit():
        raise SourceError("invalid_identity", "证券代码必须是六位 ASCII 数字。")
    if code.startswith("688"):
        return "star"
    if code.startswith(("300", "301")):
        return "chinext"
    if code.startswith(("4", "8", "920")):
        return "beijing"
    if code.startswith(("000", "001", "002", "003", "600", "601", "603", "605")):
        return "main"
    raise SourceError("unsupported_security", "首版仅处理已识别的 A 股普通股票。")


@dataclass(frozen=True)
class Quote:
    stock_code: str
    board: Board
    source: str
    source_trading_date: date | None
    source_time: datetime | None
    fetched_at: datetime
    fetched_monotonic: float
    last: Decimal | None
    bid1: Decimal | None
    ask1: Decimal | None
    previous_close: Decimal | None
    lower_limit: Decimal | None = None
    upper_limit: Decimal | None = None
    tick: Decimal = Decimal("0.01")
    tradable: bool | None = None
    phase: str | None = None
    validity: str = "pending"
    market_accepted: bool = False
    message: str = "行情证据尚未验收。"
    raw_unknown: tuple[int, ...] = field(default_factory=tuple)
    price_unit: str = "元"


def validate_quote_evidence(
    quote: Quote,
    stock_code: str,
    trading_date: date,
    now: datetime,
    monotonic_now: float,
    check_market: Callable[[Board], None] | None,
) -> datetime:
    """
    共用证券身份、市场及三路五秒有效性校验，返回已确认的源时刻。
    """
    if quote.stock_code != stock_code or quote.board != stock_board(stock_code):
        raise SourceError("quote_identity_invalid", "报价证券身份与目标证券不一致。")
    if check_market is not None:
        check_market(quote.board)
    if not quote.market_accepted:
        raise SourceError("market_pending", "证券所属市场尚未验收。")
    if (
        quote.validity != "valid"
        or quote.source_trading_date != trading_date
        or quote.source_time is None
        or quote.source_time.tzinfo is None
        or quote.fetched_at.tzinfo is None
    ):
        raise SourceError(
            "quote_pending", quote.message or "行情源日期、时刻或有效性证据缺失。"
        )
    if (
        not 0 <= monotonic_now - quote.fetched_monotonic <= 5
        or not timedelta(0) <= now - quote.fetched_at <= timedelta(seconds=5)
        or not timedelta(0) <= now - quote.source_time <= timedelta(seconds=5)
    ):
        raise SourceError("quote_stale", "行情采集时间或源时刻过期、在未来或无效。")
    return quote.source_time


class QuoteSource(Protocol):
    def fetch(self, stock_code: str) -> Quote: ...

    def close(self) -> None: ...


class QuoteSocket(Protocol):
    def settimeout(self, seconds: float, /) -> None: ...

    def send(self, data: bytes, /) -> int: ...

    def recv(self, size: int, /) -> bytes: ...

    def close(self) -> None: ...


SocketFactory = Callable[[str, int, float], QuoteSocket]


def _connect(host: str, port: int, timeout: float) -> QuoteSocket:
    return socket.create_connection((host, port), timeout=timeout)


class _Cursor:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.position = 0

    def take(self, size: int) -> bytes:
        end = self.position + size
        if end > len(self.data):
            raise SourceError("invalid_quote_frame", "报价正文截断，整次结果已丢弃。")
        value = self.data[self.position : end]
        self.position = end
        return value

    def integer(self, size: int) -> int:
        return int.from_bytes(self.take(size), "little")

    def varint(self) -> int:
        first = self.integer(1)
        negative = bool(first & 64)
        value, current, shift = first & 63, first, 6
        for _ in range(4):
            if not current & 128:
                break
            current = self.integer(1)
            value |= (current & 127) << shift
            shift += 7
        if current & 128 or value > (2147483648 if negative else 2147483647):
            raise SourceError("invalid_quote_frame", "报价整数编码溢出或未结束。")
        return -value if negative else value


class TdxQuoteSource:
    def __init__(
        self,
        host: str | None = None,
        port: int = 7709,
        *,
        socket_factory: SocketFactory = _connect,
        clock: Clock = utc_now,
        monotonic: MonotonicClock = time.monotonic,
        timeout: float = 5.0,
    ) -> None:
        self.host, self.port = host, port
        self.socket_factory, self.clock, self.monotonic = (
            socket_factory,
            clock,
            monotonic,
        )
        self.timeout = timeout
        self._lock = Lock()

    def fetch(self, stock_code: str) -> Quote:
        board = stock_board(stock_code)
        if board == "beijing":
            raise SourceError("market_pending", "通达信 TCP 北交所映射尚未验收。")
        if not self.host:
            raise SourceError(
                "quote_pending", "请配置通达信 TCP 主机；行情准入尚未验收。"
            )
        with self._lock:
            deadline = self.monotonic() + self.timeout
            sock: QuoteSocket | None = None
            try:
                sock = self.socket_factory(
                    self.host, self.port, self._remaining(deadline)
                )
                packets = [
                    "0c0218930001030003000d0001",
                    "0c0218940001030003000d0002",
                    "0c031899000120002000db0fd5d0c9ccd6a4a8af0000008fc22540130000"
                    "d500c9cc bdf0d7ea00000002",
                ]
                for packet in packets:
                    self._send(sock, bytes.fromhex(packet), deadline)
                    self._frame(sock, deadline)
                market = 1 if stock_code.startswith("6") else 0
                request = struct.pack(
                    "<HIHHIIHH", 0x010C, 0x02006320, 19, 19, 0x0005053E, 0, 0, 1
                )
                self._send(
                    sock,
                    request + bytes([market]) + stock_code.encode("ascii"),
                    deadline,
                )
                body = self._frame(sock, deadline)
                fetched_at, fetched_monotonic = self.clock(), self.monotonic()
                self._remaining(deadline)
                return self._decode(
                    body, stock_code, market, board, fetched_at, fetched_monotonic
                )
            except (OSError, zlib.error, UnicodeError, struct.error):
                raise SourceError(
                    "quote_transport_failed", "TCP 报价传输或解析失败，连接已关闭。"
                ) from None
            finally:
                if sock is not None:
                    sock.close()

    def _remaining(self, deadline: float) -> float:
        remaining = deadline - self.monotonic()
        if remaining <= 0:
            raise SourceError("quote_timeout", "TCP 报价超过总截止时间，结果已丢弃。")
        return remaining

    def _send(self, sock: QuoteSocket, data: bytes, deadline: float) -> None:
        while data:
            sock.settimeout(self._remaining(deadline))
            sent = sock.send(data)
            if sent <= 0 or sent > len(data):
                raise SourceError("quote_eof", "TCP 报价发送中断。")
            data = data[sent:]

    def _read(self, sock: QuoteSocket, size: int, deadline: float) -> bytes:
        data = bytearray()
        while len(data) < size:
            sock.settimeout(self._remaining(deadline))
            chunk = sock.recv(size - len(data))
            if not chunk:
                raise SourceError("quote_eof", "TCP 报价响应截断，连接已关闭。")
            data.extend(chunk)
        return bytes(data)

    def _frame(self, sock: QuoteSocket, deadline: float) -> bytes:
        header = self._read(sock, 16, deadline)
        wire_size, decoded_size = struct.unpack("<HH", header[12:16])
        if not wire_size or not decoded_size:
            raise SourceError("invalid_quote_frame", "TCP 报价帧长度无效。")
        wire = self._read(sock, wire_size, deadline)
        if wire_size == decoded_size:
            return wire
        decoder = zlib.decompressobj()
        body = decoder.decompress(wire, decoded_size + 1)
        if (
            len(body) != decoded_size
            or not decoder.eof
            or decoder.unused_data
            or decoder.unconsumed_tail
        ):
            raise SourceError("invalid_quote_frame", "TCP 报价压缩长度或结束标记无效。")
        return body

    def _decode(
        self,
        body: bytes,
        code: str,
        market: int,
        board: Board,
        fetched_at: datetime,
        fetched_monotonic: float,
    ) -> Quote:
        cursor = _Cursor(body)
        cursor.take(2)
        if cursor.integer(2) != 1:
            raise SourceError("invalid_quote_identity", "报价条数与请求不符。")
        received_market = cursor.integer(1)
        received_code = cursor.take(6).decode("ascii")
        if (received_market, received_code) != (market, code):
            raise SourceError("invalid_quote_identity", "报价证券身份与请求不符。")
        active1 = cursor.integer(2)
        last = cursor.varint()
        previous, opening, high, low = [cursor.varint() for _ in range(4)]
        unknown = [cursor.varint() for _ in range(4)]
        amount_raw = cursor.integer(4)
        unknown.extend(cursor.varint() for _ in range(4))
        book = [[cursor.varint() for _ in range(4)] for _ in range(5)]
        unknown.append(cursor.integer(2))
        unknown.extend(cursor.varint() for _ in range(4))
        unknown.extend([cursor.integer(2), cursor.integer(2)])
        if cursor.position != len(body):
            raise SourceError(
                "invalid_quote_frame", "报价正文含未消费数据，整次结果已丢弃。"
            )
        bid, ask, bid_volume, ask_volume = book[0]
        return Quote(
            code,
            board,
            f"通达信 TCP {self.host}:{self.port}",
            None,
            None,
            fetched_at,
            fetched_monotonic,
            Decimal(last) / 100 if last > 0 else None,
            Decimal(last + bid) / 100 if bid_volume > 0 and last + bid > 0 else None,
            Decimal(last + ask) / 100 if ask_volume > 0 and last + ask > 0 else None,
            Decimal(last + previous) / 100 if last + previous > 0 else None,
            message="源交易日期、源时刻、价格边界、停牌与市场授权尚未验收；采集时间不替代源时间。",
            raw_unknown=(active1, opening, high, low, amount_raw, *unknown),
        )

    def close(self) -> None:
        pass
