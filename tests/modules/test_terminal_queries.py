"""
用当前 xiadan 窗口导出的真实表头验证读取转换，不连接终端。
"""

from datetime import date
from decimal import Decimal

import pytest

from contracts.common import Exchange, Security, Side
from contracts.terminal import ExternalOrderReference, OrderStatus, SendStatus
from terminal.xiadan.commands import response_evidence
from terminal.xiadan.queries import QueryError, fills, orders, positions

DAY = date(2026, 11, 20)
ACCOUNT = "00004567"
ORDER_HEADER = (
    "委托时间\t证券代码\t证券名称\t操作\t备注\t委托数量\t成交数量\t委托价格\t成交均价\t撤单数量\t合同编号\t交易市场\t\n"
)
FILL_HEADER = "成交时间\t证券代码\t证券名称\t操作\t成交数量\t成交均价\t成交金额\t合同编号\t成交编号\t委托时间\t\n"


def test_positions_accepts_real_market_column_and_empty_table():
    text = "明细\t证券代码\t证券名称\t股票余额\t可用余额\t冻结数量\t交易市场\t\n" + (
        "1\t600001\t示例\t200\t100\t100\t上海Ａ股\t\n"
    )
    (item,) = positions(text)
    assert (item.security, item.quantity, item.sellable_quantity) == (Security(Exchange.SH, "600001"), 200, 100)
    assert positions("证券代码\t交易市场\t股票余额\t可用余额\t\n") == ()


def test_orders_use_query_day_and_leave_missing_amount_unknown():
    text = ORDER_HEADER + "10:00:00\t600001\t示例\t买入\t已报\t200\t100\t10.00\t9.95\t0\t0007\t上海Ａ股\t\n"
    (item,) = orders(text, ACCOUNT, DAY)
    assert item.reference.account_id == ACCOUNT
    assert item.reference.order_date == DAY
    assert item.reference.contract_number == "0007"
    assert item.security == Security(Exchange.SH, "600001")
    assert (item.side, item.quantity, item.filled_quantity, item.cancelled_quantity) == (Side.BUY, 200, 100, 0)
    assert item.filled_amount is None
    assert item.status == OrderStatus.PARTIALLY_FILLED


def test_orders_aliases_and_explicit_date_still_work():
    text = (
        "证券代码\t市场\t操作\t委托号\t委托日期\t委托数量\t成交数量\t委托价格\t撤消数量\t备注\t\n"
        "600001\t上海Ａ股\t买入\t0007\t20261120\t200\t200\t10.00\t0\t已成\t\n"
    )
    (item,) = orders(text, ACCOUNT, DAY)
    assert item.reference.contract_number == "0007"
    assert item.status == OrderStatus.FILLED
    assert item.full_fill is True


def test_partial_cancel_without_fill_keeps_remaining_order_accepted():
    text = ORDER_HEADER + "10:00:00\t600001\t示例\t买入\t部撤\t200\t0\t10.00\t0\t100\t0007\t上海Ａ股\t\n"
    (item,) = orders(text, ACCOUNT, DAY)
    assert (item.status, item.cancelled_quantity) == (OrderStatus.ACCEPTED, 100)


def test_fills_take_identity_from_same_contract_order():
    order_text = ORDER_HEADER + "10:00:00\t600001\t示例\t买入\t已报\t200\t100\t10.00\t9.95\t0\t0007\t上海Ａ股\t\n"
    (original,) = orders(order_text, ACCOUNT, DAY)
    text = FILL_HEADER + "10:00:05\t600001\t示例\t买入\t100\t9.95\t995\t0007\t0008\t10:00:00\t\n"
    (item,) = fills(text, ACCOUNT, DAY, (original,))
    assert item.reference.contract_number == "0007"
    assert item.security == original.security
    assert item.side == Side.BUY
    assert (item.fill_date, item.fill_id, item.quantity, item.amount) == (DAY, "0008", 100, Decimal(995))


def test_fill_without_order_or_market_is_not_guessed():
    text = FILL_HEADER + "10:00:05\t600001\t示例\t买入\t100\t9.95\t995\t0007\t0008\t10:00:00\t\n"
    with pytest.raises(QueryError):
        fills(text, ACCOUNT, DAY)


def test_duplicate_contract_is_rejected():
    text = ORDER_HEADER + (
        "10:00:00\t600001\t示例\t买入\t已报\t100\t0\t10.00\t0\t0\t0007\t上海Ａ股\t\n"
        "10:00:01\t600001\t示例\t买入\t已报\t100\t0\t10.00\t0\t0\t0007\t上海Ａ股\t\n"
    )
    with pytest.raises(QueryError):
        orders(text, ACCOUNT, DAY)


def test_contract_echo_is_receipt_but_not_acceptance():
    evidence = response_evidence("委托成功，合同编号：6364729039", ACCOUNT, DAY)
    assert evidence.status == SendStatus.ECHO
    assert evidence.reference is not None and evidence.reference.contract_number == "6364729039"
    failed = response_evidence("无法识别参数:100", ACCOUNT, DAY)
    assert failed.status == SendStatus.UNKNOWN and failed.reference is None


def test_cancel_success_without_contract_still_requires_independent_query():
    expected = ExternalOrderReference(ACCOUNT, DAY, "0007")
    evidence = response_evidence("撤单成功", ACCOUNT, DAY, expected)
    assert evidence.status == SendStatus.ECHO and evidence.reference == expected
    assert response_evidence("撤单失败：合同不存在", ACCOUNT, DAY, expected).status == SendStatus.UNKNOWN
