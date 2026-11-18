"""
恢复 v2 的显式 JSON 映射，保留规范化人工 payload 与完整查询证据。
"""

import json
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from contracts.common import Side
from contracts.core import QueryObservation
from contracts.market_rules import Board
from contracts.recovery import (
    AccountQuantity,
    AccountQueryScope,
    AutomaticAuthorization,
    ExternalBoundary,
    ExternalFill,
    ExternalReconciliation,
    ManualReconciliation,
    ReconciledFill,
    ReconciliationAudit,
    ReconciliationRequest,
    ReconciliationStatus,
    RecoveryCatchUp,
    RecoveryDifference,
    RecoverySource,
    RecoveryState,
    ResumeRequest,
    SideAuthorization,
)
from storage.sqlite.records import (
    _fill,
    _query,
    _query_request,
    _read_fill,
    _read_query,
    _read_query_request,
    _read_reference,
    _read_security,
    _reference,
    _security,
    dump_task,
    load_task,
)


def _external(value: ExternalFill) -> list[object]:
    return [
        value.stock_code,
        value.original_order_date.isoformat(),
        value.trading_date.isoformat(),
        value.contract_no,
        value.trade_id,
        value.side.value,
        value.quantity,
        str(value.amount_yuan),
        str(value.fee_yuan),
        value.ownership,
    ]


def _read_external(value: Any) -> ExternalFill:
    return ExternalFill(
        value[0],
        date.fromisoformat(value[1]),
        date.fromisoformat(value[2]),
        value[3],
        value[4],
        Side(value[5]),
        value[6],
        Decimal(value[7]),
        Decimal(value[8]),
        value[9],
    )


def _request(value: ReconciliationRequest) -> list[object]:
    if isinstance(value, ManualReconciliation):
        return [
            "manual",
            value.request_id,
            value.order_id,
            value.contract_no,
            value.trading_date.isoformat(),
            value.final_status,
            value.filled_quantity,
            str(value.filled_amount_yuan),
            str(value.filled_fee_yuan),
            value.pool_id,
            value.pool_quantity,
            value.source,
            [
                [item.trade_id, item.trading_date.isoformat(), item.quantity, str(item.amount_yuan), str(item.fee_yuan)]
                for item in value.fills
            ],
        ]
    if isinstance(value, ExternalReconciliation):
        return [
            "external",
            value.request_id,
            value.stock_code,
            value.history_start.isoformat(),
            value.history_end.isoformat(),
            value.source,
            [_external(item) for item in value.external_fills],
        ]
    if isinstance(value, ResumeRequest):
        return ["resume", value.request_id, value.scope]
    return [
        "catch_up",
        value.request_id,
        value.recovery_id,
        value.confirmed_differences,
        value.source,
        [_external(item) for item in value.external_fills],
    ]


def _read_request(value: Any) -> ReconciliationRequest:
    if value[0] == "manual":
        return ManualReconciliation(
            value[1],
            value[2],
            value[3],
            date.fromisoformat(value[4]),
            value[5],
            value[6],
            Decimal(value[7]),
            Decimal(value[8]),
            value[9],
            value[10],
            value[11],
            tuple(
                ReconciledFill(item[0], date.fromisoformat(item[1]), item[2], Decimal(item[3]), Decimal(item[4]))
                for item in value[12]
            ),
        )
    if value[0] == "external":
        return ExternalReconciliation(
            value[1],
            value[2],
            date.fromisoformat(value[3]),
            date.fromisoformat(value[4]),
            value[5],
            tuple(_read_external(item) for item in value[6]),
        )
    if value[0] == "resume":
        return ResumeRequest(value[1], value[2])
    if value[0] != "catch_up":
        raise ValueError("未知核对请求格式。")
    return RecoveryCatchUp(
        value[1],
        value[2],
        tuple(tuple(item) for item in value[3]),
        value[4],
        tuple(_read_external(item) for item in value[5]),
    )


def _observation(value: QueryObservation) -> list[object]:
    return [
        _query_request(value.request),
        value.observed_at.isoformat(),
        _query(value.result) if value.result else None,
        value.error,
    ]


def _read_observation(value: Any) -> QueryObservation:
    return QueryObservation(
        _read_query_request(value[0]),
        datetime.fromisoformat(value[1]),
        _read_query(value[2]) if value[2] else None,
        value[3],
    )


def dump_recovery(value: RecoveryState) -> str:
    """
    以固定字段保存恢复事实；失败观察的成交方向为空时原样保存，不补值核算。
    """
    boundary = value.boundary
    return json.dumps(
        {
            "recovery_version": 2,
            "account_id": value.account_id,
            "authorization": [
                [
                    item.enabled,
                    item.generation,
                    [
                        *item.confirmed_pools,
                        *(
                            (json.dumps((pool_id, combination_id), ensure_ascii=False), generation)
                            for pool_id, combination_id, generation in item.scopes
                        ),
                    ],
                ]
                for item in (value.authorization.buy, value.authorization.sell)
            ],
            "boundary": [
                boundary.history_start.isoformat(),
                boundary.captured_at.isoformat(),
                boundary.trusted,
                [_fill(item) for item in boundary.reflected_fills],
            ]
            if boundary
            else None,
            "quantities": [
                [
                    _security(item.security),
                    item.observed_quantity,
                    item.expected_quantity,
                    item.external_quantity,
                    item.sellable_quantity,
                    item.observed_at.isoformat(),
                    item.initial_external_quantity,
                ]
                for item in value.quantities
            ],
            "system_fills": [_fill(item) for item in value.system_fills],
            "external_fills": [_fill(item) for item in value.external_fills],
            "unresolved_stocks": [_security(item) for item in value.unresolved_stocks],
            "observations": [_observation(item) for item in value.observations],
            "audits": [
                [
                    _request(item.request),
                    item.scope,
                    item.status.value,
                    item.message,
                    item.created_at.isoformat(),
                    _observation(item.observation) if item.observation else None,
                ]
                for item in value.audits
            ],
            "sources": [
                [
                    item.recovery_id,
                    item.instance_id,
                    item.database_version,
                    item.backup_created_at.isoformat(),
                    item.history_start.isoformat(),
                    [
                        [
                            diff.table,
                            diff.identity,
                            _security(diff.security) if diff.security else None,
                            [_fill(fill) for fill in diff.original_fills],
                            diff.order_id,
                            _reference(diff.reference) if diff.reference else None,
                            dump_task(diff.original_task) if diff.original_task else None,
                        ]
                        for diff in item.differences
                    ],
                    item.trusted,
                    item.status.value,
                    item.account_id,
                    item.preserved_id,
                ]
                for item in value.sources
            ],
            "query_scopes": [[_security(item.security), item.board.value] for item in value.query_scopes],
        },
        ensure_ascii=False,
    )


def load_recovery(payload: str) -> RecoveryState:
    """
    恢复独立双侧授权、边界、观察、审计及副本差异身份，缺方向证据仍保留为空。
    """
    value = json.loads(payload)
    if value.get("recovery_version") != 2:
        raise ValueError("恢复记录不是完整 v2 格式，请显式迁移。")
    boundary = value["boundary"]
    sides = []
    if not isinstance(value["authorization"], list) or len(value["authorization"]) != 2:
        raise ValueError("双侧授权字段不完整。")
    for index, item in enumerate(value["authorization"]):
        if not isinstance(item, list) or len(item) != 3:
            raise ValueError("授权范围字段无效。")
        previous = []
        scopes = []
        for key, generation in item[2]:
            if not key.startswith("["):
                previous.append((key, generation))
                continue
            scope = json.loads(key)
            if (
                not isinstance(scope, list)
                or len(scope) != 2
                or not isinstance(scope[0], str)
                or not scope[0]
                or scope[1] is not None
                and (index == 1 or not isinstance(scope[1], str) or not scope[1])
                or type(generation) is not int
                or not 0 < generation <= item[1]
                or not item[0]
                or any(entry[:2] == tuple(scope) for entry in scopes)
            ):
                raise ValueError("授权范围身份或代次无效。")
            scopes.append((scope[0], scope[1], generation))
        sides.append(SideAuthorization(item[0], item[1], tuple(previous), tuple(scopes)))
    return RecoveryState(
        value["account_id"],
        AutomaticAuthorization(sides[0], sides[1]),
        ExternalBoundary(
            date.fromisoformat(boundary[0]),
            datetime.fromisoformat(boundary[1]),
            boundary[2],
            tuple(_read_fill(item) for item in boundary[3]),
        )
        if boundary
        else None,
        tuple(
            AccountQuantity(
                _read_security(item[0]), item[1], item[2], item[3], item[4], datetime.fromisoformat(item[5]), item[6]
            )
            for item in value["quantities"]
        ),
        tuple(_read_fill(item) for item in value["system_fills"]),
        tuple(_read_fill(item) for item in value["external_fills"]),
        tuple(_read_security(item) for item in value["unresolved_stocks"]),
        tuple(_read_observation(item) for item in value["observations"]),
        tuple(
            ReconciliationAudit(
                _read_request(item[0]),
                item[1],
                ReconciliationStatus(item[2]),
                item[3],
                datetime.fromisoformat(item[4]),
                _read_observation(item[5]) if item[5] else None,
            )
            for item in value["audits"]
        ),
        tuple(
            RecoverySource(
                item[0],
                item[1],
                item[2],
                datetime.fromisoformat(item[3]),
                date.fromisoformat(item[4]),
                tuple(
                    RecoveryDifference(
                        diff[0],
                        tuple(diff[1]),
                        _read_security(diff[2]) if diff[2] else None,
                        tuple(_read_fill(fill) for fill in diff[3]),
                        diff[4],
                        _read_reference(diff[5]) if diff[5] else None,
                        load_task(diff[6]) if diff[6] else None,
                    )
                    for diff in item[5]
                ),
                item[6],
                ReconciliationStatus(item[7]),
                item[8],
                item[9],
            )
            for item in value["sources"]
        ),
        tuple(AccountQueryScope(_read_security(item[0]), Board(item[1])) for item in value["query_scopes"]),
    )
