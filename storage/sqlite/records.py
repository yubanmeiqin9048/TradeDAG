"""
新格式合同的显式 JSON 映射，金额使用十进制字符串、日期使用 ISO 格式。
仅仓储内部使用，不读取类名、不动态加载类型，也不承载通用序列化能力。
"""

import json
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from contracts.common import Exchange, RunContext, Security, Side
from contracts.configuration import (
    BuyingConfiguration,
    ConfigurationSnapshot,
    FactorConfiguration,
    PoolConfiguration,
    SellingConfiguration,
    TimedSell,
)
from contracts.core import OperationAction, OperationRequest, TaskProgress, TaskStatus
from contracts.execution_rules import BuyPlan
from contracts.factors import CandidateScreening, FactorResult, FactorVerdict, ScreeningResult
from contracts.market import InputEvidence
from contracts.pools import BatchStatus, Candidate, CandidateBatch, PoolDay
from contracts.portfolio import Holding, Ledger, Reservation
from contracts.terminal import ExternalOrderReference, FillEvidence, SendEvidence, SendStatus


def _security(value: Security) -> list[object]:
    return [value.exchange.value, value.code, value.confirmed, value.reason]


def _read_security(value: Any) -> Security:
    return Security(Exchange(value[0]), value[1], value[2], value[3])


def _context(value: RunContext) -> list[object]:
    return [
        value.request_id,
        value.operation_id,
        value.pool_id,
        value.trading_date.isoformat(),
        value.configuration_version,
        value.snapshot_id,
        value.batch_id,
    ]


def _read_context(value: Any) -> RunContext:
    return RunContext(value[0], value[1], value[2], date.fromisoformat(value[3]), value[4], value[5], value[6])


def _configuration(value: ConfigurationSnapshot) -> list[object]:
    return [
        value.snapshot_id,
        value.version,
        value.pool_id,
        value.source_id,
        str(value.budget),
        [
            [item.factor_id, item.enabled, [[key, str(number)] for key, number in item.parameters]]
            for item in value.factors
        ],
        value.authorization_generation,
        value.trading_enabled,
        _pool_configuration(value.configuration) if value.configuration is not None else None,
    ]


def _read_configuration(value: Any) -> ConfigurationSnapshot:
    return ConfigurationSnapshot(
        value[0],
        value[1],
        value[2],
        value[3],
        Decimal(value[4]),
        tuple(
            FactorConfiguration(item[0], item[1], tuple((pair[0], Decimal(pair[1])) for pair in item[2]))
            for item in value[5]
        ),
        value[6],
        value[7],
        _read_pool_configuration(value[8]) if value[8] is not None else None,
    )


def _pool_configuration(value: PoolConfiguration) -> dict[str, object]:
    buying = value.buying
    selling = value.selling
    return {
        "name": value.name,
        "source": value.source,
        "processing_order": value.processing_order,
        "polling_enabled": value.polling_enabled,
        "polling_start": value.polling_start,
        "polling_end": value.polling_end,
        "polling_interval_seconds": value.polling_interval_seconds,
        "sort": value.sort,
        "factors": [
            [item.factor_id, item.enabled, [[key, str(number)] for key, number in item.parameters]]
            for item in value.factors
        ],
        "buying": {
            "budget_yuan": str(buying.budget_yuan),
            "allocation": buying.allocation,
            "slots": buying.slots,
            "commission_rate": str(buying.commission_rate),
            "minimum_commission_yuan": str(buying.minimum_commission_yuan),
            "transfer_rate": str(buying.transfer_rate),
            "fee_basis": buying.fee_basis,
            "buy_slippage_pct": str(buying.buy_slippage_pct),
        }
        if buying is not None
        else None,
        "selling": {
            "take_profit_pct": str(selling.take_profit_pct) if selling.take_profit_pct is not None else None,
            "stop_loss_pct": str(selling.stop_loss_pct) if selling.stop_loss_pct is not None else None,
            "max_holding_days": selling.max_holding_days,
            "timed": {"trading_days": selling.timed.trading_days, "submit_time": selling.timed.submit_time}
            if selling.timed
            else None,
            "sell_slippage_pct": str(selling.sell_slippage_pct),
            "auction_discount_pct": str(selling.auction_discount_pct)
            if selling.auction_discount_pct is not None
            else None,
        }
        if selling is not None
        else None,
    }


def _read_pool_configuration(value: Any) -> PoolConfiguration:
    buying, selling = value["buying"], value["selling"]
    return PoolConfiguration(
        value["name"],
        value["source"],
        value["processing_order"],
        value["polling_enabled"],
        value["polling_start"],
        value["polling_end"],
        value["polling_interval_seconds"],
        value["sort"],
        tuple(
            FactorConfiguration(item[0], item[1], tuple((pair[0], Decimal(pair[1])) for pair in item[2]))
            for item in value["factors"]
        ),
        BuyingConfiguration(
            Decimal(buying["budget_yuan"]),
            buying["allocation"],
            buying["slots"],
            Decimal(buying["commission_rate"]),
            Decimal(buying["minimum_commission_yuan"]),
            Decimal(buying["transfer_rate"]),
            buying["fee_basis"],
            Decimal(buying["buy_slippage_pct"]),
        )
        if buying
        else None,
        SellingConfiguration(
            Decimal(selling["take_profit_pct"]) if selling["take_profit_pct"] is not None else None,
            Decimal(selling["stop_loss_pct"]) if selling["stop_loss_pct"] is not None else None,
            selling["max_holding_days"],
            TimedSell(selling["timed"]["trading_days"], selling["timed"]["submit_time"]) if selling["timed"] else None,
            Decimal(selling["sell_slippage_pct"]),
            Decimal(selling["auction_discount_pct"]) if selling["auction_discount_pct"] is not None else None,
        )
        if selling
        else None,
    )


def dump_configuration(value: ConfigurationSnapshot) -> str:
    """
    固定保存完整配置参数与授权代次，不携带客户端或秘密。
    """
    return json.dumps(_configuration(value), ensure_ascii=False)


def load_configuration(payload: str) -> ConfigurationSnapshot:
    """
    读取当前新格式的完整配置快照。
    """
    return _read_configuration(json.loads(payload))


def _evidence(value: InputEvidence) -> list[object]:
    return [
        value.source_id,
        value.trading_date.isoformat(),
        value.source_time.isoformat(),
        value.fetched_at.isoformat(),
        value.fetched_monotonic,
        value.version,
        value.valid,
        value.reason,
    ]


def _read_evidence(value: Any) -> InputEvidence:
    return InputEvidence(
        value[0],
        date.fromisoformat(value[1]),
        datetime.fromisoformat(value[2]),
        datetime.fromisoformat(value[3]),
        value[4],
        value[5],
        value[6],
        value[7],
    )


def _batch(value: CandidateBatch) -> list[object]:
    return [
        value.batch_id,
        value.pool_id,
        value.source_id,
        value.trading_date.isoformat(),
        value.fetched_at.isoformat(),
        [[_security(item.security), item.source_order, item.name] for item in value.candidates],
        value.status.value,
        value.reason,
    ]


def _read_batch(value: Any) -> CandidateBatch:
    return CandidateBatch(
        value[0],
        value[1],
        value[2],
        date.fromisoformat(value[3]),
        datetime.fromisoformat(value[4]),
        tuple(Candidate(_read_security(item[0]), item[1], item[2]) for item in value[5]),
        BatchStatus(value[6]),
        value[7],
    )


def _factor(value: FactorResult) -> list[object]:
    return [
        value.factor_id,
        value.verdict.value,
        str(value.value) if value.value is not None else None,
        [[key, str(number)] for key, number in value.parameters],
        value.comparison,
        value.reason,
        [_evidence(item) for item in value.evidence],
    ]


def dump_pool_day(value: PoolDay) -> str:
    """
    显式保存原完整批次及最近尝试，不将失败序列化为合法空结果。
    """
    return json.dumps(
        [
            value.pool_id,
            value.trading_date.isoformat(),
            _batch(value.batch) if value.batch else None,
            _batch(value.latest),
        ],
        ensure_ascii=False,
    )


def load_pool_day(payload: str) -> PoolDay:
    """
    恢复日期、批次身份、来源顺序与最近结果。
    """
    value = json.loads(payload)
    return PoolDay(
        value[0], date.fromisoformat(value[1]), _read_batch(value[2]) if value[2] else None, _read_batch(value[3])
    )


def _read_factor(value: Any) -> FactorResult:
    return FactorResult(
        value[0],
        FactorVerdict(value[1]),
        Decimal(value[2]) if value[2] is not None else None,
        tuple((item[0], Decimal(item[1])) for item in value[3]),
        value[4],
        value[5],
        tuple(_read_evidence(item) for item in value[6]),
    )


def _screening(value: ScreeningResult) -> list[object]:
    return [
        _context(value.context),
        [
            [_security(item.security), item.verdict.value, [_factor(factor) for factor in item.factors]]
            for item in value.candidates
        ],
    ]


def _read_screening(value: Any) -> ScreeningResult:
    return ScreeningResult(
        _read_context(value[0]),
        tuple(
            CandidateScreening(
                _read_security(item[0]), FactorVerdict(item[1]), tuple(_read_factor(factor) for factor in item[2])
            )
            for item in value[1]
        ),
    )


def _plan(value: BuyPlan) -> list[object]:
    return [value.plan_id, _context(value.context), _security(value.security), value.quantity, str(value.limit_price)]


def _read_plan(value: Any) -> BuyPlan:
    return BuyPlan(value[0], _read_context(value[1]), _read_security(value[2]), value[3], Decimal(value[4]))


def _reference(value: ExternalOrderReference) -> list[str]:
    return [value.account_id, value.order_date.isoformat(), value.contract_number]


def _read_reference(value: Any) -> ExternalOrderReference:
    return ExternalOrderReference(value[0], date.fromisoformat(value[1]), value[2])


def dump_task(value: TaskProgress) -> str:
    """
    原样保存任务、快照、计划、执行身份及已取得的阶段证据。
    """
    send = value.send_evidence
    return json.dumps(
        [
            [value.request.request_id, value.request.pool_id, value.request.action],
            _context(value.context),
            _configuration(value.snapshot),
            value.status.value,
            _batch(value.batch) if value.batch is not None else None,
            _screening(value.screening) if value.screening is not None else None,
            _plan(value.plan) if value.plan is not None else None,
            value.order_id,
            [send.status.value, _reference(send.reference) if send.reference is not None else None, send.reason]
            if send is not None
            else None,
            value.message,
        ],
        ensure_ascii=False,
    )


def load_task(payload: str) -> TaskProgress:
    """
    返回纯合同值，不向核心泄漏 ORM 或 JSON 数据。
    """
    value = json.loads(payload)
    send = value[8]
    return TaskProgress(
        OperationRequest(value[0][0], value[0][1], OperationAction(value[0][2])),
        _read_context(value[1]),
        _read_configuration(value[2]),
        TaskStatus(value[3]),
        _read_batch(value[4]) if value[4] is not None else None,
        _read_screening(value[5]) if value[5] is not None else None,
        _read_plan(value[6]) if value[6] is not None else None,
        value[7],
        SendEvidence(SendStatus(send[0]), _read_reference(send[1]) if send[1] is not None else None, send[2])
        if send is not None
        else None,
        value[9],
    )


def dump_ledger(value: Ledger) -> str:
    """
    现金、份额、预占、逐笔去重证据共用一个版本一记录。
    """
    return json.dumps(
        [
            str(value.cash),
            [[item.pool_id, _security(item.security), item.quantity, str(item.cost)] for item in value.holdings],
            [
                [
                    item.order_id,
                    item.plan_id,
                    item.pool_id,
                    _security(item.security),
                    str(item.amount),
                    item.remaining_quantity,
                ]
                for item in value.reservations
            ],
            [
                [
                    _reference(item.reference),
                    item.fill_date.isoformat(),
                    item.fill_id,
                    _security(item.security),
                    item.side.value,
                    item.quantity,
                    str(item.amount),
                    str(item.fee) if item.fee is not None else None,
                ]
                for item in value.fills
            ],
        ],
        ensure_ascii=False,
    )


def load_ledger(payload: str) -> Ledger:
    """
    保留合同号和成交编号原文，金额不经过二进制浮点转换。
    """
    value = json.loads(payload)
    return Ledger(
        Decimal(value[0]),
        tuple(Holding(item[0], _read_security(item[1]), item[2], Decimal(item[3])) for item in value[1]),
        tuple(
            Reservation(item[0], item[1], item[2], _read_security(item[3]), Decimal(item[4]), item[5])
            for item in value[2]
        ),
        tuple(
            FillEvidence(
                _read_reference(item[0]),
                date.fromisoformat(item[1]),
                item[2],
                _read_security(item[3]),
                Side(item[4]),
                item[5],
                Decimal(item[6]),
                Decimal(item[7]) if item[7] is not None else None,
            )
            for item in value[3]
        ),
    )
