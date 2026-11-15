"""
仅核对已记录的独立证据，不访问来源、账户或 Windows。
"""

from contracts.acceptance import (
    AcceptanceCapability,
    AcceptanceRecord,
    AcceptanceRequest,
    AcceptanceRequirement,
    CapabilityDecision,
    EvidenceOrigin,
    Verification,
)


def check_requirement(
    requirement: AcceptanceRequirement, request: AcceptanceRequest, records: tuple[AcceptanceRecord, ...]
) -> CapabilityDecision:
    """
    精确身份/版本/推导/规则/账户匹配，已验日期范围须包含本次需求范围，端点含等号。
    """
    scope = requirement.scope
    matches = tuple(
        record
        for record in records
        if record.implementation == requirement.implementation
        and record.capability == requirement.capability
        and record.applicability.exchange == scope.exchange
        and record.applicability.board == scope.board
        and record.applicability.date_basis == scope.date_basis
        and record.applicability.rule_version == scope.rule_version
        and record.applicability.account_id == scope.account_id
        and record.applicability.start <= scope.start <= scope.end <= record.applicability.end
        and record.verified_at.utcoffset() is not None
        and record.verified_at <= request.at
    )
    latest = max(matches, key=lambda record: (record.verified_at, record.evidence_id), default=None)
    terminal = requirement.capability in (
        AcceptanceCapability.QUERY,
        AcceptanceCapability.SUBMIT,
        AcceptanceCapability.CANCEL,
        AcceptanceCapability.RECOVERY,
    )
    accepted = (
        latest is not None
        and latest.result == "passed"
        and latest.verification
        in ((Verification.WINDOWS,) if terminal else (Verification.ONLINE, Verification.WINDOWS))
        and latest.origin == EvidenceOrigin.INDEPENDENT
        and not latest.implementation.simulated
        and latest.reviewed_by.strip() != ""
        and latest.reviewed_by != latest.implementation.implementation_id
        and latest.version == latest.implementation.version
        and bool(latest.reference.strip())
        and bool(latest.notes.strip())
        and scope.exchange == request.security.exchange
        and scope.account_id == request.account_id
        and scope.start <= request.trading_date <= scope.end
        and bool(scope.date_basis.strip())
    )
    return CapabilityDecision(
        requirement,
        requirement.supported,
        requirement.current_available,
        accepted,
        latest.evidence_id if latest else None,
        "" if accepted else "缺少匹配身份、版本、能力、市场、日期及推导范围的独立现场通过证据。",
    )
