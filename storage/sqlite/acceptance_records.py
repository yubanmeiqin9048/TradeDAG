"""
验收证据的固定 JSON 映射；只使用显式字段，不依赖 Adapter 标志或动态类型加载。
"""

import json
from datetime import date, datetime

from contracts.acceptance import (
    AcceptanceCapability,
    AcceptanceRecord,
    AcceptanceScope,
    EvidenceOrigin,
    ImplementationIdentity,
    Verification,
)
from contracts.common import Exchange
from contracts.market_rules import Board


def dump_acceptance(value: AcceptanceRecord) -> str:
    """
    保存 HTTP 既有字段及精确类型化身份、能力、市场/日期范围。
    """
    scope = value.applicability
    return json.dumps(
        {
            "evidence_id": value.evidence_id,
            "scope": value.scope,
            "key": value.key,
            "item": value.item,
            "result": value.result,
            "verification": value.verification.value,
            "version": value.version,
            "reference": value.reference,
            "notes": value.notes,
            "verified_at": value.verified_at.isoformat(),
            "implementation": [
                value.implementation.implementation_id,
                value.implementation.version,
                value.implementation.simulated,
            ],
            "capability": value.capability.value,
            "applicability": [
                scope.exchange.value,
                scope.board.value,
                scope.start.isoformat(),
                scope.end.isoformat(),
                scope.date_basis,
                scope.rule_version,
                scope.account_id,
            ],
            "origin": value.origin.value,
            "reviewed_by": value.reviewed_by,
        },
        ensure_ascii=False,
    )


def load_acceptance(payload: str) -> AcceptanceRecord:
    """
    恢复固定新格式，缺类型化范围的旧记录不猜测转换。
    """
    value = json.loads(payload)
    scope = value["applicability"]
    implementation = value["implementation"]
    return AcceptanceRecord(
        value["evidence_id"],
        value["scope"],
        value["key"],
        value["item"],
        value["result"],
        Verification(value["verification"]),
        value["version"],
        value["reference"],
        value["notes"],
        datetime.fromisoformat(value["verified_at"]),
        ImplementationIdentity(implementation[0], implementation[1], implementation[2]),
        AcceptanceCapability(value["capability"]),
        AcceptanceScope(
            Exchange(scope[0]),
            Board(scope[1]),
            date.fromisoformat(scope[2]),
            date.fromisoformat(scope[3]),
            scope[4],
            scope[5],
            scope[6],
        ),
        EvidenceOrigin(value["origin"]),
        value["reviewed_by"],
    )
