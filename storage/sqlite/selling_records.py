"""
DB7 卖出计划与份额分配的显式映射，不导入旧格式或动态加载合同类型。
"""

from decimal import Decimal
from typing import Any

from contracts.common import RunContext, Security
from contracts.execution_rules import LotAllocation, SellPlan
from contracts.portfolio import SellReservation


def sell_plan_record(value: SellPlan) -> list[object]:
    """
    身份由主映射保存，本记录固定数量、价格、原 lot 分配与触发原因。
    """
    return [
        value.quantity,
        str(value.limit_price),
        [[item.lot_id, item.quantity] for item in value.allocations],
        list(value.triggers),
        value.resume_order_id,
    ]


def read_sell_plan(value: Any, plan_id: str, context: RunContext, security: Security) -> SellPlan:
    """
    只读取当前 DB7 的固定卖出计划。
    """
    return SellPlan(
        plan_id,
        context,
        security,
        value[0],
        Decimal(value[1]),
        tuple(LotAllocation(item[0], item[1]) for item in value[2]),
        tuple(value[3]),
        value[4],
    )


def sell_reservation_record(value: SellReservation) -> list[object]:
    """
    保存未成交数量及逐 lot 剩余分配，重开不重新计算分配。
    """
    return [
        value.order_id,
        value.plan_id,
        value.pool_id,
        value.remaining_quantity,
        [[item.lot_id, item.quantity] for item in value.allocations],
    ]


def read_sell_reservation(value: Any, security: Security) -> SellReservation:
    """
    恢复原身份及部分成交后剩余的 lot 分配。
    """
    return SellReservation(
        value[0], value[1], value[2], security, value[3], tuple(LotAllocation(item[0], item[1]) for item in value[4])
    )
