"""
固定正式 SDK 模型与内存传输夹具；不构造真实传输，不登录 BaoStock。
"""

from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pytest

from contracts.common import Deadline, Exchange, Security
from contracts.market import DailyField
from market.adapters.baostock import BaoStockAdapter
from market.adapters.eltdx import EltdxAdapter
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
