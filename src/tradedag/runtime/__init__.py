"""
TradeDAG 运行时装配、统一数据库结构登记与后台监督器出口。
"""

from tradedag.runtime.capabilities import BoundCapabilities, bind_capability_slots
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.runtime.supervisor import WorkerSupervisor
from tradedag.runtime.workbench import Workbench, assemble_workbench, open_workbench

__all__ = [
    "ALL_SCHEMA_COMPONENTS",
    "BoundCapabilities",
    "Workbench",
    "WorkerSupervisor",
    "assemble_workbench",
    "bind_capability_slots",
    "open_workbench",
]
