import struct
import zlib
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from trading.market_data import SourceError
from trading.quotes import TdxQuoteSource


def varint(value: int) -> bytes:
    negative = value < 0
    value = abs(value)
    first = (value & 63) | (64 if negative else 0)
    value >>= 6
    output = bytearray([first | (128 if value else 0)])
    while value:
        next_byte = value & 127
        value >>= 7
        output.append(next_byte | (128 if value else 0))
    return bytes(output)


def quote_body(code: bytes = b"000001", market: int = 0) -> bytes:
    # 人工构造：当前10元、昨收9.8元、买一9.99元、卖一10.01元。
    values = [1000, -20, -10, 10, -30, 0, 0, 10, 1]
    record = bytes([market]) + code + b"\x01\x00"
    record += b"".join(varint(value) for value in values) + bytes(4)
    record += b"".join(varint(value) for value in [1, 1, 0, 0])
    record += b"".join(varint(value) for value in [-1, 1, 10, 12] * 5)
    record += bytes(2) + bytes(4) + bytes(4)
    return b"\x00\x00\x01\x00" + record


def frame(body: bytes, compressed: bool = False) -> bytes:
    wire = zlib.compress(body) if compressed else body
    return bytes(12) + struct.pack("<HH", len(wire), len(body)) + wire


class FragmentedSocket:
    def __init__(self, incoming: bytes) -> None:
        self.incoming = incoming
        self.sent = bytearray()
        self.closed = False

    def settimeout(self, seconds: float) -> None:
        assert 0 < seconds <= 5

    def send(self, data: bytes) -> int:
        self.sent.extend(data[:3])
        return min(len(data), 3)

    def recv(self, size: int) -> bytes:
        data = self.incoming[: min(size, 2)]
        self.incoming = self.incoming[len(data) :]
        return data

    def close(self) -> None:
        self.closed = True


def test_tcp_quote_normalizes_book_without_guessing_source_date() -> None:
    sock = FragmentedSocket(frame(b"ok") * 3 + frame(quote_body(), True))
    source = TdxQuoteSource(
        "fixture-host",
        socket_factory=lambda _host, _port, _timeout: sock,
        clock=lambda: datetime(2026, 11, 13, 2, tzinfo=UTC),
        monotonic=lambda: 100.0,
    )
    quote = source.fetch("000001")
    assert quote.last == Decimal("10.00")
    assert quote.bid1 == Decimal("9.99") and quote.ask1 == Decimal("10.01")
    assert quote.previous_close == Decimal("9.80")
    assert quote.source_trading_date is None and quote.source_time is None
    assert quote.fetched_monotonic == 100.0 and quote.fetched_at.hour == 2
    assert quote.validity == "pending" and "源交易日期" in quote.message
    assert quote.lower_limit is None and quote.upper_limit is None
    assert bytes(sock.sent[-29:]) == bytes.fromhex(
        "0c0120630002130013003e050500000000000000010000303030303031"
    )
    assert len(sock.sent) == 97 and sock.closed


@pytest.mark.parametrize(
    "failure",
    [
        "eof",
        "compression",
        "length",
        "identity",
        "count",
        "varint",
        "trailing",
        "deadline",
    ],
)
def test_tcp_rejects_incomplete_or_ambiguous_evidence_and_closes_connection(
    failure: str,
) -> None:
    body = quote_body()
    if failure == "identity":
        body = quote_body(b"600001", 1)
    if failure == "count":
        body = body[:2] + b"\x02\x00" + body[4:]
    if failure == "varint":
        body = body[:13] + b"\xff" * 8
    if failure == "trailing":
        body += b"x"
    response = frame(body, True)
    if failure == "eof":
        response = response[:-1]
    if failure == "compression":
        response = bytes(12) + struct.pack("<HH", 3, 30) + b"bad"
    if failure == "length":
        response = response[:14] + b"\x01\x00" + response[16:]
    sock = FragmentedSocket(frame(b"ok") * 3 + response)
    ticks = iter([0.0, 0.0, 6.0])
    source = TdxQuoteSource(
        "fixture-host",
        socket_factory=lambda *_: sock,
        monotonic=(lambda: next(ticks)) if failure == "deadline" else lambda: 0.0,
    )
    with pytest.raises(SourceError) as error:
        source.fetch("000001")
    assert "fixture-host" not in str(error.value)
    assert sock.closed
