"""
固定正式 SDK 模型与内存传输夹具；不构造真实传输，不登录 BaoStock。
"""

from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pytest

from contracts.common import Deadline, Exchange, Security
from contracts.market import DailyField, QuoteField, QuoteRequest, ResultStatus
from market.adapters.baostock import BaoStockAdapter
from market.adapters.eltdx import EltdxAdapter
from market.service import MarketService
from tests.modules.market.test_history import Clock


def test_eltdx_335_real_models_over_memory_transport() -> None:
    eltdx = pytest.importorskip("eltdx")
    from eltdx.models.kline import KlineBar, KlineSeries
    from eltdx.transport import InMemoryTransport

    assert eltdx.__version__ == "3.3.5"
    bar = KlineBar(
        time=datetime(2026, 11, 13),
        open=10,
        close=10.5,
        high=11,
        low=9,
        open_price_milli=10000,
        close_price_milli=10500,
        high_price_milli=11000,
        low_price_milli=9000,
        last_close_price_milli=8000,
        volume_raw=0xFFFFFFFF,
        amount_raw=0xFFFFFFFF,
        volume_wire_value=1.255,
        volume_lots=1.255,
        amount=1300.5,
        open_delta_raw=0,
        close_delta_raw=0,
        high_delta_raw=0,
        low_delta_raw=0,
    )
    page = KlineSeries("sz", 0, "000001", 9, 0, "day", 0, 800, 0, "none", 0, None, (bar,))

    class Pages(InMemoryTransport):
        def execute(self, command: int, payload: dict[str, Any] | None = None) -> KlineSeries:
            assert payload is not None
            assert payload["adjust"] == "none" and payload["period"] == "day"
            return page if payload["start"] == 0 else replace(page, bars=())

    client = eltdx.TdxClient(transport=Pages(), probe_hosts=False)
    clock = Clock()
    adapter = EltdxAdapter(client, clock)
    result = adapter.history(
        Security(Exchange.SZ, "000001", True), date(2026, 11, 13), date(2026, 11, 15), Deadline(110)
    )
    assert not result.issues
    assert result.bars[0].get(DailyField.VOLUME).value == Decimal("125.500")
    assert result.bars[0].get(DailyField.AMOUNT).value == Decimal("1300.5")
    assert result.bars[0].get(DailyField.PRECLOSE).value is None
    assert adapter.close(Deadline(110))


def test_baostock_094_result_data_without_socket_or_dataframe() -> None:
    pytest.importorskip("baostock")
    from baostock.data.resultset import ResultData

    class SDK:
        def query_trade_dates(self, start_date: str, end_date: str) -> ResultData:
            result = ResultData()
            result.error_code = "0"
            result.setFields("calendar_date,is_trading_day")
            result.setData('{"record":[["2026-11-13","1"],["2026-11-14","0"]]}')
            return result

    clock = Clock()
    result = BaoStockAdapter(SDK(), clock).calendar(date(2026, 11, 13), date(2026, 11, 14), Deadline(110))
    assert not result.issues
    assert [day.is_trading_day for day in result.days] == [True, False]
    assert result.days[0].evidence[0].sdk_version == "0.9.4"


@pytest.mark.parametrize("failure", ["none", "eof", "error", "raise", "empty_success"])
def test_baostock_real_full_page_requires_confirmed_next_response(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    import json
    from datetime import timedelta

    from baostock.data import resultset
    from baostock.data.messageheader import to_message_header
    from baostock.data.resultset import ResultData

    start = date(2020, 1, 1)
    end = start + timedelta(days=1999)

    class SDK:
        def query_trade_dates(self, start_date: str, end_date: str) -> ResultData:
            result = ResultData()
            result.error_code = "0"
            result.msg_type = "33"  # ty: ignore[invalid-assignment] — SDK 整数初始占位在真实协议中被字符串覆盖。
            result.msg_body = "query_trade_dates\x01anonymous\x011\x012000"
            result.cur_page_num = "1"
            result.setFields("calendar_date,is_trading_day")
            result.setData(
                json.dumps({"record": [[(start + timedelta(days=i)).isoformat(), "1"] for i in range(2000)]})
            )
            return result

    def send_msg(message: str) -> str | None:
        if failure == "none":
            return None
        if failure == "eof":
            return ""
        if failure == "raise":
            raise EOFError("token=secret")
        if failure == "empty_success":
            body = '0\x01\x01query_trade_dates\x01anonymous\x012\x012000\x01{"record":[]}'
            return to_message_header("34", len(body)) + body + "\n"
        body = "1001\x01token=secret"
        return to_message_header("34", len(body)) + body + "\n"

    monkeypatch.setattr(resultset.sock, "send_msg", send_msg)
    result = BaoStockAdapter(SDK(), Clock()).calendar(start, end, Deadline(110))
    if failure == "empty_success":
        assert len(result.days) == 2000
        assert not result.issues
        return
    assert result.days == ()
    assert result.issues[0].code == "source_failure"
    assert "secret" not in repr(result)


def test_eltdx_335_snapshot_depth_and_status_formal_models_keep_pending_dates() -> None:
    eltdx = pytest.importorskip("eltdx")
    from eltdx.models.quote import LegacyQuote, QuoteLevel, QuoteRefreshPage, QuoteRefreshRecord, QuoteSnapshot
    from eltdx.protocol.constants import TYPE_REFRESH_STREAM
    from eltdx.transport import InMemoryTransport

    from tests.modules.market.test_history import BaoSDK

    common: dict[str, Any] = {
        "exchange": "sz",
        "market_id": 0,
        "code": "000001",
        "last_price": 10.5,
        "pre_close_price": 10,
        "open_price": 10.2,
        "high_price": 11,
        "low_price": 10,
        "unknown_after_time_raw": 0,
        "total_hand": 1,
        "current_hand": 1,
        "amount": 1300.5,
        "amount_raw": 0xFFFFFFFF,
        "inside_dish": 0,
        "outer_disc": 0,
        "unknown_after_outer_raw": 0,
        "open_amount_raw": 0,
        "open_amount_yuan": 0,
        "buy_levels": (QuoteLevel(10.4, 1, 0),),
        "sell_levels": (QuoteLevel(10.5, 2, 0),),
    }
    snapshot = QuoteSnapshot(**common, active1=1, time_raw=100000, tail_raw=b"")
    depth_args = dict(common)
    depth_args.pop("unknown_after_time_raw")
    depth_args["last_close_price"] = depth_args.pop("pre_close_price")
    depth_args["buy_levels"] = (QuoteLevel(0, 0, 0),) * 5
    depth_args["sell_levels"] = tuple(QuoteLevel(10.5 + i / 10, 2, 0) for i in range(5))
    depth = QuoteRefreshRecord(**depth_args, active=1, update_time_raw=100001, status_or_reserved_raw=0, tail_raw=b"")
    legacy = LegacyQuote(
        **common,
        active1=1,
        server_time_raw=100002,
        trading_status_raw=0x20,
        tail_metrics_raw=(0, 0, 0, 0),
        rise_speed_raw=None,
        active2=None,
    )

    class Memory(InMemoryTransport):
        def execute(self, command: int, payload: dict[str, Any] | None = None) -> Any:
            assert payload is not None and payload["codes"] == ["sz000001"]
            if command == 0x054C:
                return [snapshot]
            if command == TYPE_REFRESH_STREAM:
                return QuoteRefreshPage(("sz000001",), (depth,), b"")
            if command == 0x053E:
                return [legacy]
            raise AssertionError("内存夹具不支持此命令")

    clock = Clock()
    client = eltdx.TdxClient(transport=Memory(), probe_hosts=False)
    adapter = EltdxAdapter(client, clock)
    market = MarketService(adapter, BaoStockAdapter(BaoSDK(), clock), clock)
    result = market.quote(
        QuoteRequest(
            Security(Exchange.SZ, "000001", True), date(2026, 11, 16), (QuoteField.LAST, QuoteField.TRADING), 5
        ),
        Deadline(110),
    )
    assert result.status == ResultStatus.UNAVAILABLE
    assert result.get(QuoteField.LAST).value == Decimal("10.5")
    assert result.get(QuoteField.TRADING).value is False
    assert result.get(QuoteField.AMOUNT).value == Decimal("1300.5")
    assert result.book is not None and result.book.missing_bids == result.book.missing_asks == ()
    assert all(level.no_order for level in result.book.bids)
    assert result.book.asks[0].quantity == Decimal(200)
    assert all(e.trading_date is None and e.source_time is None for e in result.book.evidence)
    assert adapter.close(Deadline(110))
