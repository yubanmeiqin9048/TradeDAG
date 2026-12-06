"""
终端接入能力 v8 公开接口包。
"""

from .capability import (
    API_VERSION,
    TERMINAL_API_VERSION,
    TERMINAL_CAPABILITY_ID,
    TerminalCapability,
    TerminalSession,
)
from .context import AccountIdentityError, BeforeSendError, CommandContext
from .models import (
    AccountEvidence,
    AccountPosition,
    ActivityEvidence,
    Exchange,
    ExternalOrderReference,
    FillEvidence,
    OrderEvidence,
    OrderFreeze,
    OrderRequest,
    OrderStatus,
    QueryEvidence,
    ReconciliationEvidence,
    ResourceScope,
    Security,
    SendEvidence,
    SendStatus,
    Side,
    StopSignal,
    TerminalCall,
)
from .session import ManagedSession

__all__ = [
    "API_VERSION",
    "TERMINAL_API_VERSION",
    "TERMINAL_CAPABILITY_ID",
    "AccountEvidence",
    "AccountIdentityError",
    "AccountPosition",
    "ActivityEvidence",
    "BeforeSendError",
    "CommandContext",
    "Exchange",
    "ExternalOrderReference",
    "FillEvidence",
    "ManagedSession",
    "OrderEvidence",
    "OrderFreeze",
    "OrderRequest",
    "OrderStatus",
    "QueryEvidence",
    "ReconciliationEvidence",
    "ResourceScope",
    "Security",
    "SendEvidence",
    "SendStatus",
    "Side",
    "StopSignal",
    "TerminalCall",
    "TerminalCapability",
    "TerminalSession",
]
