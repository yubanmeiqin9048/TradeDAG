"""
独立验收记录的显式保存、查询与动作准入；构造和查询不触发现场工作。
"""

from datetime import date, datetime

from acceptance.checks.evidence import check_requirement
from contracts.acceptance import (
    AcceptanceAction,
    AcceptanceCapability,
    AcceptanceDecision,
    AcceptanceRecord,
    AcceptanceRequest,
    EvidenceOrigin,
    ImplementationIdentity,
    Verification,
)
from contracts.common import Security
from contracts.errors import ContractViolation, StorageUnavailable
from contracts.market_rules import TradingAction
from contracts.storage import AcceptanceReader, AcceptanceStorage, CommitOutcome

REQUIRED = {
    AcceptanceAction.SUBMIT: frozenset(
        (AcceptanceCapability.QUOTE, AcceptanceCapability.MARKET_RULES, AcceptanceCapability.SUBMIT)
    ),
    AcceptanceAction.CANCEL: frozenset((AcceptanceCapability.MARKET_RULES, AcceptanceCapability.CANCEL)),
    AcceptanceAction.QUERY: frozenset((AcceptanceCapability.QUERY,)),
    AcceptanceAction.RECOVER: frozenset((AcceptanceCapability.QUERY, AcceptanceCapability.RECOVERY)),
}


class AcceptanceService:
    """
    仅消费类型化持久证据；支持能力、当前可用与独立验收分别保留。
    """

    def __init__(self, records: AcceptanceReader, *, writer: AcceptanceStorage | None = None) -> None:
        self._records = records
        self._writer = writer

    def save_record(self, record: AcceptanceRecord) -> None:
        """
        通过显式注入的写能力可靠保存管理登记证据，不进行现场验收。
        """
        if self._writer is None:
            raise ContractViolation("验收记录写能力未装配。")
        self.record(record, self._writer)

    def public_availability(
        self, identities: tuple[ImplementationIdentity, ...], account_id: str, at: datetime
    ) -> tuple[tuple[str, bool, str], ...]:
        """
        展示完整检查项覆盖；离线、自我声明、错版、错账户及过期记录不算生产验收。
        """
        checklist = {
            "source:pool": ("identity_date", "opening_units"),
            "source:calendar": ("coverage_refresh",),
            "source:history": ("units_suspension", "cash_dividend", "bonus_split", "rights_issue", "beijing_coverage"),
            "source:quotes": ("identity_time", "book_bounds", "gap_lunch", "authorization"),
            **{
                f"market:{key}": ("identity", "quotes", "rules", "terminal")
                for key in ("main", "chinext", "star", "beijing")
            },
            "terminal:xiadan": ("daily_query", "query", "submit", "cancel", "gap_lunch", "interruption"),
            "terminal:portable": ("runtime", "paths", "lifecycle", "upgrade_restore"),
        }
        result = []
        for group, required in checklist.items():
            scope, key = group.split(":")
            matched = tuple(record for record in self.records() if record.scope == scope and record.key == key)
            available = bool(account_id) and all(
                any(
                    record.item == item
                    and record.result == "passed"
                    and record.implementation in identities
                    and not record.implementation.simulated
                    and record.origin == EvidenceOrigin.INDEPENDENT
                    and record.reviewed_by.strip()
                    and record.reviewed_by != record.implementation.implementation_id
                    and record.version == record.implementation.version
                    and record.applicability.account_id == account_id
                    and record.applicability.start <= at.date() <= record.applicability.end
                    and record.verified_at <= at
                    and record.verification
                    in ((Verification.WINDOWS,) if scope == "terminal" else (Verification.ONLINE, Verification.WINDOWS))
                    for record in matched
                )
                for item in required
            )
            result.append(
                (
                    group,
                    available,
                    "独立现场检查项覆盖已满足。" if available else "独立现场检查项或实际装配范围尚未完整满足。",
                )
            )
        return tuple(result)

    def records(self) -> tuple[AcceptanceRecord, ...]:
        """
        返回已提交证据；保留旧 HTTP 字段供后续管理转换。
        """
        return self._records.acceptance_records()

    def record(self, record: AcceptanceRecord, storage: AcceptanceStorage) -> None:
        """
        显式短事务保存证据；相同标识不能改写，只有可靠提交才报告保存完成。
        """
        if (
            not all(
                value.strip()
                for value in (
                    record.evidence_id,
                    record.scope,
                    record.key,
                    record.item,
                    record.version,
                    record.reference,
                    record.notes,
                    record.implementation.implementation_id,
                    record.implementation.version,
                    record.applicability.date_basis,
                )
            )
            or record.result not in ("passed", "failed", "pending")
            or record.version != record.implementation.version
            or record.verified_at.utcoffset() is None
            or record.applicability.start > record.applicability.end
        ):
            raise ContractViolation("验收身份、版本、适用日期、时间或证据引用不完整。")
        with storage.acceptance_transaction() as transaction:
            transaction.put_acceptance_record(record)
            if transaction.commit() != CommitOutcome.COMMITTED:
                raise StorageUnavailable("验收记录提交失败或无法确认，不能据此开放生产。")

    def check(self, account_id: str, security: Security, trading_date: date) -> AcceptanceDecision:
        """
        最小核心入口缺少实际实现和能力范围，明确阻断，等待装配切换完整合同。
        """
        return AcceptanceDecision(account_id, security, trading_date, False, "缺少实际实现及动作验收范围。")

    def evaluate(self, request: AcceptanceRequest) -> AcceptanceDecision:
        """
        查询、提交、撤单、恢复独立判断，不因来源不可用而阻止无关查询或管理。
        """
        reasons: list[str] = []
        if request.at.utcoffset() is None:
            return AcceptanceDecision(
                request.account_id, request.security, request.trading_date, False, "准入时间须带时区。"
            )
        records = self.records()
        checks = tuple(check_requirement(requirement, request, records) for requirement in request.requirements)
        capabilities = {item.requirement.capability for item in checks}
        if not REQUIRED.get(request.action, frozenset()) or not REQUIRED[request.action] <= capabilities:
            reasons.append("动作所需的独立验收能力不完整。")
        if not request.security.confirmed or not request.account_id.strip():
            reasons.append("账户或证券身份未确认。")
        if request.action in (AcceptanceAction.SUBMIT, AcceptanceAction.CANCEL):
            rules = request.rules
            expected = (
                (TradingAction.BUY, TradingAction.SELL)
                if request.action == AcceptanceAction.SUBMIT
                else (TradingAction.CANCEL,)
            )
            if (
                rules is None
                or not rules.allowed
                or not rules.applicable
                or rules.security != request.security
                or rules.trading_date != request.trading_date
                or rules.evaluated_at != request.at
                or rules.action not in expected
                or any(
                    item.requirement.scope.board != rules.board
                    or item.requirement.scope.rule_version != rules.rule_version
                    for item in checks
                )
            ):
                reasons.append("缺少本次身份、日期、动作和版本一致的规则通过结果。")
            elif (
                not any(
                    item.requirement.capability == AcceptanceCapability.MARKET_RULES
                    and item.requirement.implementation.implementation_id == rules.implementation_id
                    and item.requirement.implementation.version == rules.rule_version
                    for item in checks
                )
                or request.action == AcceptanceAction.SUBMIT
                and (
                    not rules.data_valid
                    or not rules.inputs_sufficient
                    or not rules.dependencies
                    or any(
                        not any(
                            item.requirement.capability == AcceptanceCapability.QUOTE
                            and item.requirement.implementation.implementation_id == dependency.source_id
                            and item.requirement.implementation.version == dependency.implementation_version
                            and item.requirement.scope.date_basis == dependency.date_basis
                            for item in checks
                        )
                        for dependency in rules.dependencies
                    )
                )
            ):
                reasons.append("验收范围未绑定规则实际消费的实现、SDK 版本或逐股日期推导路径。")
        if any(not item.supported for item in checks):
            reasons.append("实际实现不支持所需能力。")
        if any(not item.current_available for item in checks):
            reasons.append("所需实现当前不可用。")
        if any(not item.accepted for item in checks):
            reasons.append("独立验收证据不足或仅为离线/模拟/实现自我声明。")
        allowed = not reasons
        return AcceptanceDecision(
            request.account_id,
            request.security,
            request.trading_date,
            allowed,
            "；".join(reasons),
            allowed,
            checks,
            request.rules,
            request.action,
        )
