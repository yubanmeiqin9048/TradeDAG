"""
独立验收消费者流程；类型化现场证据夹具只验证准入逻辑，不声明真实验收。
"""

from dataclasses import replace

import pytest

from acceptance.service import AcceptanceService
from contracts.acceptance import (
    AcceptanceAction,
    AcceptanceCapability,
    AcceptanceRecord,
    AcceptanceRequest,
    AcceptanceRequirement,
    AcceptanceScope,
    EvidenceOrigin,
    ImplementationIdentity,
    Verification,
)
from tests.modules.test_market_rules import trade_fixture


class Records:
    def __init__(self, records: tuple[AcceptanceRecord, ...] = ()) -> None:
        self.records = records

    def acceptance_records(self) -> tuple[AcceptanceRecord, ...]:
        return self.records


def acceptance_fixture() -> tuple[AcceptanceService, AcceptanceRequest]:
    rules, trade = trade_fixture()
    decision = rules.evaluate_trade(trade)
    assert decision.board is not None
    scope = AcceptanceScope(
        trade.security.exchange,
        decision.board,
        trade.trading_date,
        trade.trading_date,
        decision.dependencies[0].date_basis,
        decision.rule_version,
        "account-1",
    )
    requirements = tuple(
        AcceptanceRequirement(ImplementationIdentity(identity, version), capability, scope, True, True)
        for identity, version, capability in (
            ("eltdx", decision.dependencies[0].implementation_version, AcceptanceCapability.QUOTE),
            (decision.implementation_id, decision.rule_version, AcceptanceCapability.MARKET_RULES),
            ("xiadan", "1", AcceptanceCapability.SUBMIT),
        )
    )
    records = tuple(
        AcceptanceRecord(
            f"evidence-{index}",
            "terminal" if requirement.implementation.implementation_id == "xiadan" else "market",
            "main",
            requirement.capability.value,
            "passed",
            Verification.WINDOWS,
            requirement.implementation.version,
            "fixture://independent-evidence",
            "隔离类型化现场证据样例；未实际连接来源或账户",
            trade.at,
            requirement.implementation,
            requirement.capability,
            scope,
            reviewed_by="independent-reviewer",
        )
        for index, requirement in enumerate(requirements)
    )
    service = AcceptanceService(Records(records))
    request = AcceptanceRequest(
        "account-1", trade.security, trade.trading_date, AcceptanceAction.SUBMIT, trade.at, requirements, decision
    )
    return service, request


def test_quote_rules_and_independent_acceptance_consumer_flow() -> None:
    service, request = acceptance_fixture()
    result = service.evaluate(request)
    assert result.allowed and result.production_allowed
    assert result.rules is request.rules
    assert all(check.supported and check.current_available and check.accepted for check in result.checks)
    changed = replace(request.requirements[-1], implementation=ImplementationIdentity("xiadan", "2"))
    result = service.evaluate(replace(request, requirements=(*request.requirements[:-1], changed)))
    assert not result.allowed
    assert result.checks[-1].supported and result.checks[-1].current_available
    assert not result.checks[-1].accepted


@pytest.mark.parametrize("kind", ["offline", "simulated", "adapter", "missing", "future", "failed", "reviewer"])
def test_non_independent_or_non_live_evidence_cannot_open_production(kind: str) -> None:
    service, request = acceptance_fixture()
    records = list(service.records())
    target = records[-1]
    if kind == "offline":
        target = replace(target, verification=Verification.OFFLINE)
    elif kind == "simulated":
        target = replace(target, implementation=replace(target.implementation, simulated=True))
        requirement = replace(request.requirements[-1], implementation=target.implementation)
        request = replace(request, requirements=(*request.requirements[:-1], requirement))
    elif kind == "adapter":
        target = replace(target, origin=EvidenceOrigin.ADAPTER)
    elif kind == "future":
        from datetime import timedelta

        target = replace(target, verified_at=target.verified_at + timedelta(seconds=1))
    elif kind == "failed":
        target = replace(target, result="failed")
    elif kind == "reviewer":
        target = replace(target, reviewed_by=target.implementation.implementation_id)
    records[-1] = target
    if kind == "missing":
        records.pop()
    decision = AcceptanceService(Records(tuple(records))).evaluate(request)
    assert not decision.allowed and not decision.production_allowed
    assert not decision.checks[-1].accepted


@pytest.mark.parametrize("field", ["exchange", "board", "start", "end", "date_basis", "rule_version", "account_id"])
def test_market_date_derivation_rule_and_account_scope_must_match(field: str) -> None:
    from datetime import timedelta

    from contracts.common import Exchange
    from contracts.market_rules import Board

    service, request = acceptance_fixture()
    scope = request.requirements[-1].scope
    changes = {
        "exchange": Exchange.SH,
        "board": Board.STAR,
        "start": scope.start - timedelta(days=1),
        "end": scope.end + timedelta(days=1),
        "date_basis": "另一日期推导版本",
        "rule_version": "rules-2",
        "account_id": "account-2",
    }
    requirement = replace(request.requirements[-1], scope=replace(scope, **{field: changes[field]}))
    decision = service.evaluate(replace(request, requirements=(*request.requirements[:-1], requirement)))
    assert not decision.allowed
    assert not decision.checks[-1].accepted


@pytest.mark.parametrize("field", ["supported", "current_available"])
def test_implementation_capability_and_current_availability_do_not_rewrite_acceptance(field: str) -> None:
    service, request = acceptance_fixture()
    requirement = replace(request.requirements[-1], **{field: False})
    result = service.evaluate(replace(request, requirements=(*request.requirements[:-1], requirement)))
    assert not result.allowed
    assert result.checks[-1].accepted
    assert getattr(result.checks[-1], field) is False


@pytest.mark.parametrize("action", [AcceptanceAction.QUERY, AcceptanceAction.CANCEL, AcceptanceAction.RECOVER])
def test_submit_acceptance_cannot_replace_query_cancel_or_recovery(action: AcceptanceAction) -> None:
    service, request = acceptance_fixture()
    assert not service.evaluate(replace(request, action=action)).allowed


def test_query_works_without_quote_rules_or_submit_when_its_own_evidence_is_complete() -> None:
    service, request = acceptance_fixture()
    requirement = replace(request.requirements[-1], capability=AcceptanceCapability.QUERY)
    record = replace(service.records()[-1], capability=AcceptanceCapability.QUERY)
    query = replace(request, action=AcceptanceAction.QUERY, requirements=(requirement,), rules=None)
    assert AcceptanceService(Records((record,))).evaluate(query).allowed
    recover = replace(query, action=AcceptanceAction.RECOVER)
    assert not AcceptanceService(Records((record,))).evaluate(recover).allowed


def test_latest_failure_revokes_previous_pass_in_same_scope() -> None:
    from datetime import timedelta

    service, request = acceptance_fixture()
    passed = service.records()[-1]
    failed = replace(
        passed, evidence_id="later", result="failed", verified_at=passed.verified_at + timedelta(seconds=1)
    )
    records = (*service.records(), failed)
    request = replace(
        request,
        action=AcceptanceAction.QUERY,
        rules=None,
        at=failed.verified_at,
        requirements=(replace(request.requirements[-1], capability=AcceptanceCapability.QUERY),),
    )
    records = tuple(replace(record, capability=AcceptanceCapability.QUERY) for record in records)
    result = AcceptanceService(Records(records)).evaluate(request)
    assert not result.allowed
    assert result.checks[0].evidence_id == "later"


@pytest.mark.parametrize("field", ["source_id", "implementation_version", "date_basis"])
def test_acceptance_binds_actual_quote_dependencies_even_if_another_scope_was_accepted(field: str) -> None:
    service, request = acceptance_fixture()
    assert request.rules is not None
    dependency = replace(request.rules.dependencies[0], **{field: "other"})
    changed = replace(request, rules=replace(request.rules, dependencies=(dependency,)))
    result = service.evaluate(changed)
    assert not result.allowed
    assert all(check.accepted for check in result.checks)


def test_cancel_uses_own_acceptance_and_phase_without_depending_on_quote_availability() -> None:
    from contracts.market_rules import RuleRequest, TradingAction
    from market_rules.service import MarketRulesService

    service, request = acceptance_fixture()
    decision = MarketRulesService().evaluate_trade(
        RuleRequest(request.security, request.trading_date, TradingAction.CANCEL, request.at, 100)
    )
    requirement = replace(request.requirements[-1], capability=AcceptanceCapability.CANCEL)
    record = replace(service.records()[-1], capability=AcceptanceCapability.CANCEL)
    records = (service.records()[1], record)
    cancel = replace(
        request, action=AcceptanceAction.CANCEL, requirements=(request.requirements[1], requirement), rules=decision
    )
    assert AcceptanceService(Records(records)).evaluate(cancel).allowed


def test_query_and_recovery_need_distinct_evidence_and_do_not_depend_on_market_sources() -> None:
    service, request = acceptance_fixture()
    query = replace(request.requirements[-1], capability=AcceptanceCapability.QUERY)
    recovery = replace(query, capability=AcceptanceCapability.RECOVERY)
    record = replace(service.records()[-1], capability=AcceptanceCapability.QUERY)
    recovery_record = replace(record, evidence_id="recovery", capability=AcceptanceCapability.RECOVERY)
    request = replace(request, action=AcceptanceAction.RECOVER, requirements=(query, recovery), rules=None)
    assert AcceptanceService(Records((record, recovery_record))).evaluate(request).allowed
