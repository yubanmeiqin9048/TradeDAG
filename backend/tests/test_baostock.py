import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from trading.baostock import BaoStockSource
from trading.config import Settings
from trading.deployment import database_engine, initialize_database
from trading.market_data import SourceError


class SDKTransport:
    def __init__(self, *, truncated: bool = False) -> None:
        self.messages: list[str] = []
        self.truncated = truncated
        self.closed = False

    def connect(self, deadline: float) -> None:
        self.closed = False

    def exchange(self, message: str, deadline: float) -> str:
        self.messages.append(message)
        parts = message[21:].split("\1")
        if parts[0] == "login":
            body = "0\1ok\1login\1anonymous"
        else:
            page = int(parts[2])
            if page == 2 and self.truncated:
                raise SourceError("source_failure", "BaoStock 响应中途断开。")
            rows = [["2026-01-01", "0"]] * 2000 if page == 1 else []
            body = "\1".join(
                [
                    "0",
                    "ok",
                    "query_trade_dates",
                    "anonymous",
                    str(page),
                    "2000",
                    json.dumps({"record": rows}),
                    "2026-01-01",
                    "2031-06-23",
                    "calendar_date,is_trading_day",
                ]
            )
        return (
            "00.9.40\1"
            + ("01" if parts[0] == "login" else "34")
            + "\1"
            + str(len(body)).zfill(10)
            + body
            + "\n"
        )

    def close(self) -> None:
        self.closed = True


def test_sdk_collects_exact_2000_row_page_and_does_not_accept_a_failed_next_page(
    tmp_path: Path,
) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    initialize_database(settings)
    engine = database_engine(settings.data_dir)
    transport = SDKTransport(truncated=True)
    source = BaoStockSource(
        engine, transport=transport, clock=lambda: datetime(2026, 1, 1, tzinfo=UTC)
    )
    with pytest.raises(SourceError, match="断开"):
        source.query_trade_dates(date(2026, 1, 1), date(2031, 6, 23))
    assert len(transport.messages) == 3
    assert transport.closed
    source.close()
    engine.dispose()


@pytest.mark.parametrize("version", [b"00.9.10", b"00.9.40"])
@pytest.mark.parametrize("encoding", ["compressed", "checksum", "bad_checksum"])
def test_bounded_transport_handles_short_writes_fragments_and_compressed_frames(
    version: bytes,
    encoding: str,
) -> None:
    import zlib

    from trading.baostock import BoundedBaoStockTransport

    payload = b"0\1ok\1data\n"
    packed = zlib.compress(payload) if encoding == "compressed" else payload
    frame = (
        version
        + (b"\x0196\x01" if encoding == "compressed" else b"\x0134\x01")
        + str(len(packed)).zfill(10).encode()
        + packed
    )
    if encoding != "compressed":
        checksum = zlib.crc32(frame) + (1 if encoding == "bad_checksum" else 0)
        frame += b"\x01" + str(checksum).encode()
    frame += b"<![CDATA[]]>\n"

    class Connection:
        def __init__(self) -> None:
            self.remaining = frame
            self.sent = b""
            self.closed = False

        def settimeout(self, value: float) -> None:
            assert value > 0

        def send(self, data: bytes) -> int:
            self.sent += data[:2]
            return len(data[:2])

        def recv(self, size: int) -> bytes:
            data, self.remaining = (
                self.remaining[: min(3, size)],
                self.remaining[min(3, size) :],
            )
            return data

        def close(self) -> None:
            self.closed = True

    connection = Connection()
    transport = BoundedBaoStockTransport(
        connector=lambda timeout: connection, monotonic=lambda: 0
    )
    transport.connect(10)
    if encoding == "bad_checksum":
        with pytest.raises(SourceError, match="格式无效"):
            transport.exchange("request", 10)
        assert connection.closed
        return
    assert transport.exchange("request", 10)[21:] == payload.decode()
    assert connection.sent == b"request\n"
    transport.close()
    assert connection.closed


@pytest.mark.parametrize("case", ["eof", "corrupt", "deadline", "oversized"])
def test_transport_discards_bad_or_slow_frames_and_closes_connection(case: str) -> None:
    from trading.baostock import BoundedBaoStockTransport

    class Connection:
        closed = False
        ticks = 0.0

        def settimeout(self, value: float) -> None:
            pass

        def send(self, data: bytes) -> int:
            return len(data)

        def recv(self, size: int) -> bytes:
            self.ticks += 0.6
            return {
                "eof": b"",
                "corrupt": b"00.9.40\x0196\x010000000003bad<![CDATA[]]>\n",
                "deadline": b"0",
                "oversized": b"00.9.40\x0134\x019999999999",
            }[case][:size]

        def close(self) -> None:
            self.closed = True

    connection = Connection()
    transport = BoundedBaoStockTransport(
        connector=lambda timeout: connection, monotonic=lambda: connection.ticks
    )
    transport.connect(1)
    with pytest.raises(SourceError):
        transport.exchange("request", 1)
    assert connection.closed


def test_daily_quota_is_durable_counts_failed_attempts_and_resets_on_shanghai_day(
    tmp_path: Path,
) -> None:
    from sqlalchemy.orm import Session
    from trading.models import SourceQuota

    settings = Settings(data_dir=tmp_path / "data")
    initialize_database(settings)
    engine = database_engine(settings.data_dir)
    with Session(engine) as session:
        session.add(SourceQuota(day="2026-01-01", requests=49999))
        session.commit()
    now = datetime(2026, 1, 1, 1, tzinfo=UTC)
    transport = SDKTransport(truncated=True)
    source = BaoStockSource(engine, transport=transport, clock=lambda: now)
    with pytest.raises(SourceError, match="额度"):
        source.query_trade_dates(date(2026, 1, 1), date(2026, 1, 1))
    assert len(transport.messages) == 1
    source.close()
    restarted = BaoStockSource(engine, transport=transport, clock=lambda: now)
    with pytest.raises(SourceError, match="额度"):
        restarted.query_trade_dates(date(2026, 1, 1), date(2026, 1, 1))
    assert len(transport.messages) == 1
    now = datetime(2026, 1, 1, 16, tzinfo=UTC)
    with pytest.raises(SourceError, match="断开"):
        restarted.query_trade_dates(date(2026, 1, 1), date(2026, 1, 1))
    assert len(transport.messages) == 4
    restarted.close()
    engine.dispose()
