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
    CombinationConfiguration,
    CombinationRevision,
    ConfigurationRevision,
    ConfigurationSnapshot,
    FactorConfiguration,
    PoolConfiguration,
    SelectionIdentity,
    SellingConfiguration,
    TimedSell,
)
from contracts.core import (
    CancelAction,
    CancelState,
    OperationAction,
    OperationRequest,
    OperationTrigger,
    OrderProgress,
    OrderState,
    QueryObservation,
    TaskProgress,
    TaskStatus,
)
from contracts.execution_rules import BuyItem, BuyPlan, SellItem, SellPlan
from contracts.factors import CandidateScreening, FactorResult, FactorVerdict, ScreeningResult
from contracts.market import (
    CalendarDay,
    CalendarDayStatus,
    CalendarRequest,
    CalendarResult,
    DailyBar,
    DailyField,
    FieldEvidence,
    FieldValue,
    InputEvidence,
    MarketIssue,
    OpeningRequest,
    OpeningResult,
    QuoteEvidence,
    QuoteField,
    QuoteValue,
    ResultStatus,
)
from contracts.market_rules import Board
from contracts.pools import BatchStatus, Candidate, CandidateBatch, PoolDay
from contracts.portfolio import Holding, HoldingLot, Ledger, Reservation, TradingPause
from contracts.terminal import (
    AccountPosition,
    AccountSnapshot,
    CancelRequest,
    EvidenceKind,
    ExternalOrderReference,
    FillEvidence,
    HistoryCoverage,
    LateEvidence,
    OrderEvidence,
    OrderStatus,
    QueryCoverage,
    QueryRequest,
    QueryResult,
    SendEvidence,
    SendStatus,
)
from storage.sqlite.selling_records import (
    read_sell_plan,
    read_sell_reservation,
    sell_plan_record,
    sell_reservation_record,
)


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
        value.saved_at.isoformat() if value.saved_at else None,
        [
            [
                item.version,
                item.saved_at.isoformat() if item.saved_at else None,
                _pool_configuration(item.configuration) if item.configuration else None,
            ]
            for item in value.history
        ],
        *(
            [_selection(value.selection)]
            if value.selection or value.combination_id or value.combination_revisions
            else []
        ),
        *(
            [
                [
                    value.combination_id,
                    value.polling_generation,
                    [
                        [item.combination_id, _selection(item.selection), item.polling_generation]
                        for item in value.combination_revisions
                    ],
                ]
            ]
            if value.combination_id or value.combination_revisions
            else []
        ),
    ]


def _selection(value: SelectionIdentity | None) -> list[object] | None:
    return [value.plan_id, value.version, value.rules, value.code_digest] if value else None


def _read_selection(value: Any) -> SelectionIdentity:
    return SelectionIdentity(value[0], value[1], tuple(value[2]), value[3])


def _read_configuration(value: Any) -> ConfigurationSnapshot:
    if not isinstance(value, list) or len(value) not in (11, 12, 13):
        raise ValueError("配置记录不是完整 DB10 格式。")
    selection = value[11] if len(value) >= 12 else None
    combination_id, polling_generation, revisions = value[12] if len(value) == 13 else (None, 0, [])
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
        datetime.fromisoformat(value[9]) if value[9] else None,
        tuple(
            ConfigurationRevision(
                item[0],
                datetime.fromisoformat(item[1]) if item[1] else None,
                _read_pool_configuration(item[2]) if item[2] else None,
            )
            for item in value[10]
        ),
        _read_selection(selection) if selection else None,
        combination_id,
        polling_generation,
        tuple(CombinationRevision(item[0], _read_selection(item[1]), item[2]) for item in revisions),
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
        **({"legacy_mapping_reason": value.legacy_mapping_reason} if value.legacy_mapping_reason else {}),
        **({"selection_plan": value.selection_plan} if value.selection_plan != "configured" else {}),
        **(
            {
                "combinations": [
                    [
                        item.combination_id,
                        item.source,
                        item.polling_enabled,
                        item.polling_start,
                        item.polling_end,
                        item.polling_interval_seconds,
                        item.selection_plan,
                    ]
                    for item in value.combinations
                ]
            }
            if value.combinations is not None
            else {}
        ),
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
        value.get("selection_plan", "configured"),
        tuple(CombinationConfiguration(*item) for item in value["combinations"]) if "combinations" in value else None,
        value.get("legacy_mapping_reason", ""),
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
        [
            [
                _security(item.security),
                item.source_order,
                item.name,
                *([str(item.source_opening_change)] if item.source_opening_change is not None else []),
            ]
            for item in value.candidates
        ],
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
        tuple(
            Candidate(_read_security(item[0]), item[1], item[2], Decimal(item[3]) if len(item) > 3 else None)
            for item in value[5]
        ),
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
        [day.isoformat() for day in value.input_dates],
        [_daily_bar(bar) for bar in value.history],
        _opening(value.opening) if value.opening else None,
        _calendar(value.calendar) if value.calendar else None,
        [_issue(item) for item in value.history_issues],
        *([value.step, value.basis] if value.step or value.basis else []),
    ]


def _field_evidence(value: FieldEvidence) -> dict[str, object]:
    return {
        "source_id": value.source_id,
        "trading_date": value.trading_date.isoformat(),
        "fetched_at": value.fetched_at.isoformat(),
        "fetched_monotonic": value.fetched_monotonic,
        "version": value.version,
        "sdk_version": value.sdk_version,
        "source_time": value.source_time.isoformat() if value.source_time else None,
        "date_basis": value.date_basis,
        "quantum": str(value.quantum) if value.quantum is not None else None,
        "rounding": value.rounding,
    }


def _read_field_evidence(value: Any) -> FieldEvidence:
    return FieldEvidence(
        value["source_id"],
        date.fromisoformat(value["trading_date"]),
        datetime.fromisoformat(value["fetched_at"]),
        value["fetched_monotonic"],
        value["version"],
        value["sdk_version"],
        datetime.fromisoformat(value["source_time"]) if value["source_time"] else None,
        value["date_basis"],
        Decimal(value["quantum"]) if value["quantum"] is not None else None,
        value["rounding"],
    )


def _number(value: Decimal | bool | None) -> str | bool | None:
    return str(value) if isinstance(value, Decimal) else value


def _read_number(value: Any) -> Decimal | bool | None:
    return Decimal(value) if isinstance(value, str) else value


def _daily_bar(value: DailyBar) -> dict[str, object]:
    return {
        "security": _security(value.security),
        "trading_date": value.trading_date.isoformat(),
        "fields": [
            {
                "field": item.field.value,
                "value": _number(item.value),
                "reason": item.reason,
                "observations": [_number(number) for number in item.observations],
                "evidence": [_field_evidence(evidence) for evidence in item.evidence],
            }
            for item in value.fields
        ],
    }


def _read_daily_bar(value: Any) -> DailyBar:
    return DailyBar(
        _read_security(value["security"]),
        date.fromisoformat(value["trading_date"]),
        tuple(
            FieldValue(
                DailyField(item["field"]),
                _read_number(item["value"]),
                tuple(_read_field_evidence(evidence) for evidence in item["evidence"]),
                item["reason"],
                tuple(Decimal(number) if isinstance(number, str) else number for number in item["observations"]),
            )
            for item in value["fields"]
        ),
    )


def _quote_evidence(value: QuoteEvidence) -> dict[str, object]:
    return {
        "source_id": value.source_id,
        "trading_date": value.trading_date.isoformat() if value.trading_date else None,
        "source_time": value.source_time.isoformat() if value.source_time else None,
        "fetched_at": value.fetched_at.isoformat(),
        "fetched_monotonic": value.fetched_monotonic,
        "version": value.version,
        "sdk_version": value.sdk_version,
        "date_basis": value.date_basis,
        "phase": value.phase,
        "opening_formed": value.opening_formed,
        "quantum": str(value.quantum) if value.quantum is not None else None,
        "rounding": value.rounding,
    }


def _read_quote_evidence(value: Any) -> QuoteEvidence:
    return QuoteEvidence(
        value["source_id"],
        date.fromisoformat(value["trading_date"]) if value["trading_date"] else None,
        datetime.fromisoformat(value["source_time"]) if value["source_time"] else None,
        datetime.fromisoformat(value["fetched_at"]),
        value["fetched_monotonic"],
        value["version"],
        value["sdk_version"],
        value["date_basis"],
        value["phase"],
        value["opening_formed"],
        Decimal(value["quantum"]) if value["quantum"] is not None else None,
        value["rounding"],
    )


def _quote_value(value: QuoteValue) -> dict[str, object]:
    return {
        "field": value.field.value,
        "value": _number(value.value),
        "usable": value.usable,
        "reason": value.reason,
        "evidence": [_quote_evidence(item) for item in value.evidence],
        "observations": [_number(item) for item in value.observations],
    }


def _read_quote_value(value: Any) -> QuoteValue:
    return QuoteValue(
        QuoteField(value["field"]),
        _read_number(value["value"]),
        tuple(_read_quote_evidence(item) for item in value["evidence"]),
        value["usable"],
        value["reason"],
        tuple(Decimal(item) if isinstance(item, str) else item for item in value["observations"]),
    )


def _opening(value: OpeningResult) -> dict[str, object]:
    return {
        "security": _security(value.request.security),
        "trading_date": value.request.trading_date.isoformat(),
        "opening": _quote_value(value.opening),
        "preclose": _quote_value(value.preclose),
        "percent": str(value.percent) if value.percent is not None else None,
        "version": value.version,
        "status": value.status.value,
        "issues": [
            {
                "code": item.code,
                "source_id": item.source_id,
                "reason": item.reason,
                "trading_date": item.trading_date.isoformat() if item.trading_date else None,
                "field": item.field.value if item.field else None,
            }
            for item in value.issues
        ],
    }


def _issue(value: MarketIssue) -> dict[str, object]:
    return {
        "code": value.code,
        "source_id": value.source_id,
        "reason": value.reason,
        "trading_date": value.trading_date.isoformat() if value.trading_date else None,
        "field": value.field.value if value.field else None,
    }


def _read_issue(value: Any) -> MarketIssue:
    return MarketIssue(
        value["code"],
        value["source_id"],
        value["reason"],
        date.fromisoformat(value["trading_date"]) if value["trading_date"] else None,
        DailyField(value["field"]) if value["field"] else None,
    )


def _calendar(value: CalendarResult) -> dict[str, object]:
    return {
        "exchange": value.request.exchange.value,
        "start": value.request.start.isoformat(),
        "end": value.request.end.isoformat(),
        "status": value.status.value,
        "calendar_basis": value.calendar_basis,
        "issues": [_issue(item) for item in value.issues],
        "days": [
            {
                "trading_date": item.trading_date.isoformat(),
                "is_trading_day": item.is_trading_day,
                "reason": item.reason,
                **(
                    {"day_status": item.status.value}
                    if item.status == CalendarDayStatus.CONFLICT and item.reason != "日历来源冲突"
                    else {}
                ),
                "evidence": [_field_evidence(evidence) for evidence in item.evidence],
            }
            for item in value.days
        ],
    }


def _read_calendar(value: Any) -> CalendarResult:
    return CalendarResult(
        CalendarRequest(
            Exchange(value["exchange"]), date.fromisoformat(value["start"]), date.fromisoformat(value["end"])
        ),
        tuple(
            CalendarDay(
                date.fromisoformat(item["trading_date"]),
                item["is_trading_day"],
                tuple(_read_field_evidence(evidence) for evidence in item["evidence"]),
                item["reason"],
                CalendarDayStatus(
                    item.get(
                        "day_status",
                        "conflict" if item["is_trading_day"] is None and item["reason"] == "日历来源冲突" else "normal",
                    )
                ),
            )
            for item in value["days"]
        ),
        ResultStatus(value["status"]),
        tuple(_read_issue(item) for item in value["issues"]),
        value["calendar_basis"],
    )


def _read_opening(value: Any) -> OpeningResult:
    return OpeningResult(
        OpeningRequest(_read_security(value["security"]), date.fromisoformat(value["trading_date"])),
        _read_quote_value(value["opening"]),
        _read_quote_value(value["preclose"]),
        Decimal(value["percent"]) if value["percent"] is not None else None,
        value["version"],
        ResultStatus(value["status"]),
        tuple(
            MarketIssue(
                item["code"],
                item["source_id"],
                item["reason"],
                date.fromisoformat(item["trading_date"]) if item["trading_date"] else None,
                DailyField(item["field"]) if item["field"] else None,
            )
            for item in value["issues"]
        ),
    )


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
            *([value.source_id] if value.source_id is not None else []),
        ],
        ensure_ascii=False,
    )


def load_pool_day(payload: str) -> PoolDay:
    """
    恢复日期、批次身份、来源顺序与最近结果。
    """
    value = json.loads(payload)
    return PoolDay(
        value[0],
        date.fromisoformat(value[1]),
        _read_batch(value[2]) if value[2] else None,
        _read_batch(value[3]),
        value[4] if len(value) == 5 else None,
    )


def pool_day_key(pool_id: str, source_id: str | None) -> str:
    """
    在现有表中编码策略命名空间；无策略时保持旧数据库的主键。
    """
    return pool_id if source_id is None else json.dumps([pool_id, source_id], separators=(",", ":"))


def _read_factor(value: Any, calendars: list[tuple[Any, CalendarResult]]) -> FactorResult:
    calendar = None
    if value[10]:
        # 同轮因子常引用同一份多年日历，恢复时共用冻结证据，避免按股票及因子重复分配。
        calendar = next((result for raw, result in calendars if raw == value[10]), None)
        if calendar is None:
            calendar = _read_calendar(value[10])
            calendars.append((value[10], calendar))
    return FactorResult(
        value[0],
        FactorVerdict(value[1]),
        Decimal(value[2]) if value[2] is not None else None,
        tuple((item[0], Decimal(item[1])) for item in value[3]),
        value[4],
        value[5],
        tuple(_read_evidence(item) for item in value[6]),
        tuple(date.fromisoformat(day) for day in value[7]),
        tuple(_read_daily_bar(bar) for bar in value[8]),
        _read_opening(value[9]) if value[9] else None,
        calendar,
        tuple(_read_issue(item) for item in value[11]),
        value[12] if len(value) > 12 else "",
        value[13] if len(value) > 13 else "",
    )


def _screening(value: ScreeningResult) -> list[object]:
    return [
        _context(value.context),
        [
            [
                _security(item.security),
                item.verdict.value,
                [_factor(factor) for factor in item.factors],
                *(
                    [item.reason, str(item.score) if item.score is not None else None, item.rank]
                    if item.reason or item.score is not None or item.rank is not None
                    else []
                ),
            ]
            for item in value.candidates
        ],
        *(
            [[_security(item) for item in value.ordered] if value.ordered is not None else None, value.blocked_reason]
            if value.ordered is not None or value.blocked_reason
            else []
        ),
    ]


def _read_screening(value: Any) -> ScreeningResult:
    calendars: list[tuple[Any, CalendarResult]] = []
    return ScreeningResult(
        _read_context(value[0]),
        tuple(
            CandidateScreening(
                _read_security(item[0]),
                FactorVerdict(item[1]),
                tuple(_read_factor(factor, calendars) for factor in item[2]),
                item[3] if len(item) > 3 else "",
                Decimal(item[4]) if len(item) > 4 and item[4] is not None else None,
                item[5] if len(item) > 5 else None,
            )
            for item in value[1]
        ),
        tuple(_read_security(item) for item in value[2]) if len(value) > 2 and value[2] is not None else None,
        value[3] if len(value) > 3 else "",
    )


def _plan(value: BuyPlan | SellPlan) -> list[object]:
    if isinstance(value, SellPlan):
        return ["sell", value.plan_id, _context(value.context), _security(value.security), sell_plan_record(value)]
    return [
        "buy",
        value.plan_id,
        _context(value.context),
        _security(value.security),
        value.quantity,
        str(value.limit_price),
        str(value.allocation),
        str(value.principal),
        str(value.fee),
    ]


def _read_plan(value: Any) -> BuyPlan | SellPlan:
    if value[0] == "sell":
        return read_sell_plan(value[4], value[1], _read_context(value[2]), _read_security(value[3]))
    return _read_buy_plan(value)


def _read_buy_plan(value: Any) -> BuyPlan:
    if value[0] != "buy":
        raise ValueError("买入计划格式无效。")
    value = value[1:]
    return BuyPlan(
        value[0],
        _read_context(value[1]),
        _read_security(value[2]),
        value[3],
        Decimal(value[4]),
        Decimal(value[5]),
        Decimal(value[6]),
        Decimal(value[7]),
    )


def _reference(value: ExternalOrderReference) -> list[str]:
    return [value.account_id, value.order_date.isoformat(), value.contract_number]


def _read_reference(value: Any) -> ExternalOrderReference:
    return ExternalOrderReference(value[0], date.fromisoformat(value[1]), value[2])


def _order(value: OrderEvidence) -> list[object]:
    return [
        _reference(value.reference),
        _security(value.security),
        value.side.value,
        value.quantity,
        str(value.limit_price),
        value.filled_quantity,
        str(value.filled_amount),
        value.full_fill,
        value.status,
        value.cancelled_quantity,
    ]


def _read_order(value: Any) -> OrderEvidence:
    return OrderEvidence(
        _read_reference(value[0]),
        _read_security(value[1]),
        Side(value[2]),
        value[3],
        Decimal(value[4]),
        value[5],
        Decimal(value[6]),
        value[7],
        OrderStatus(value[8]) if value[8] in OrderStatus else value[8],
        value[9],
    )


def _fill(value: FillEvidence) -> list[object]:
    return [
        _reference(value.reference),
        value.fill_date.isoformat(),
        value.fill_id,
        _security(value.security),
        value.side.value if value.side is not None else None,
        value.quantity,
        str(value.amount),
        str(value.fee) if value.fee is not None else None,
    ]


def _read_fill(value: Any) -> FillEvidence:
    return FillEvidence(
        _read_reference(value[0]),
        date.fromisoformat(value[1]),
        value[2],
        _read_security(value[3]),
        Side(value[4]) if value[4] is not None else None,
        value[5],
        Decimal(value[6]),
        Decimal(value[7]) if value[7] is not None else None,
    )


def _position(value: AccountPosition) -> list[object]:
    return [_security(value.security), value.quantity, value.sellable_quantity]


def _read_position(value: Any) -> AccountPosition:
    return AccountPosition(_read_security(value[0]), value[1], value[2])


def _query_request(value: QueryRequest) -> list[object]:
    return [
        value.trading_date.isoformat(),
        value.history_start.isoformat() if value.history_start else None,
        value.history_end.isoformat() if value.history_end else None,
        value.request_id,
    ]


def _read_query_request(value: Any) -> QueryRequest:
    return QueryRequest(
        date.fromisoformat(value[0]),
        date.fromisoformat(value[1]) if value[1] else None,
        date.fromisoformat(value[2]) if value[2] else None,
        value[3],
    )


def _query(value: QueryResult) -> dict[str, object]:
    account = value.account
    history = value.history
    return {
        "account_id": value.account_id,
        "order_date": value.order_date.isoformat(),
        "complete": value.complete,
        "orders": [_order(item) for item in value.orders],
        "fills": [_fill(item) for item in value.fills],
        "reason": value.reason,
        "account": [
            account.account_id,
            account.trading_date.isoformat(),
            account.started_at.isoformat(),
            account.completed_at.isoformat(),
            str(account.available_cash) if account.available_cash is not None else None,
            account.complete,
            account.reason,
            [_position(item) for item in account.positions],
        ]
        if account
        else None,
        "positions": [_position(item) for item in value.positions],
        "coverage": [
            [
                item.kind.value,
                item.trading_date.isoformat(),
                item.started_at.isoformat(),
                item.completed_at.isoformat(),
                item.complete,
                item.reason,
            ]
            for item in value.coverage
        ],
        "history": [
            history.requested_start.isoformat(),
            history.requested_end.isoformat(),
            history.covered_start.isoformat() if history.covered_start else None,
            history.covered_end.isoformat() if history.covered_end else None,
            history.complete,
            history.reason,
        ]
        if history
        else None,
    }


def _read_query(value: Any) -> QueryResult:
    account, history = value["account"], value["history"]
    return QueryResult(
        value["account_id"],
        date.fromisoformat(value["order_date"]),
        value["complete"],
        tuple(_read_order(item) for item in value["orders"]),
        tuple(_read_fill(item) for item in value["fills"]),
        value["reason"],
        AccountSnapshot(
            account[0],
            date.fromisoformat(account[1]),
            datetime.fromisoformat(account[2]),
            datetime.fromisoformat(account[3]),
            Decimal(account[4]) if account[4] is not None else None,
            account[5],
            account[6],
            tuple(_read_position(item) for item in account[7]),
        )
        if account
        else None,
        tuple(_read_position(item) for item in value["positions"]),
        tuple(
            QueryCoverage(
                EvidenceKind(item[0]),
                date.fromisoformat(item[1]),
                datetime.fromisoformat(item[2]),
                datetime.fromisoformat(item[3]),
                item[4],
                item[5],
            )
            for item in value["coverage"]
        ),
        HistoryCoverage(
            date.fromisoformat(history[0]),
            date.fromisoformat(history[1]),
            date.fromisoformat(history[2]) if history[2] else None,
            date.fromisoformat(history[3]) if history[3] else None,
            history[4],
            history[5],
        )
        if history
        else None,
    )


def _cancel(value: CancelAction) -> list[object]:
    request = value.request
    return [
        [
            request.action_id,
            _reference(request.reference),
            _security(request.security),
            request.side.value,
            request.quantity,
            str(request.limit_price),
        ],
        value.possibly_sent_at.isoformat(),
        _send(value.receipt) if value.receipt else None,
        value.state.value,
    ]


def _read_cancel(value: Any) -> CancelAction:
    request = value[0]
    return CancelAction(
        CancelRequest(
            request[0],
            _read_reference(request[1]),
            _read_security(request[2]),
            Side(request[3]),
            request[4],
            Decimal(request[5]),
        ),
        datetime.fromisoformat(value[1]),
        _read_send(value[2]) if value[2] else None,
        CancelState(value[3]),
    )


def dump_task(value: TaskProgress) -> str:
    """
    原样保存任务、快照、计划、执行身份及已取得的阶段证据。
    """
    send = value.send_evidence
    return json.dumps(
        [
            [
                value.request.request_id,
                value.request.pool_id,
                value.request.action,
                value.request.trigger,
                _security(value.request.security) if value.request.security else None,
                value.request.resume_order_id,
                value.request.target_id,
                *([value.request.combination_id] if value.request.combination_id else []),
            ],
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
            [
                [
                    _security(item.security),
                    item.reason,
                    _plan(item.plan) if item.plan else None,
                    _opening(item.opening) if item.opening else None,
                ]
                for item in value.buy_items
            ],
            [
                [
                    item.order_id,
                    _plan(item.plan),
                    item.status.value,
                    item.possibly_sent_at.isoformat() if item.possibly_sent_at else None,
                    _send(item.send_evidence) if item.send_evidence else None,
                    item.message,
                    item.state.value,
                    item.side.value,
                    _order(item.order_evidence) if item.order_evidence else None,
                    [_cancel(action) for action in item.cancel_actions],
                    item.board.value if item.board else None,
                    _reference(item.reconciled_reference) if item.reconciled_reference else None,
                ]
                for item in value.orders
            ],
            [
                [
                    _query_request(item.request),
                    item.observed_at.isoformat(),
                    _query(item.result) if item.result else None,
                    item.error,
                ]
                for item in value.queries
            ],
            [
                [
                    item.operation,
                    item.request_id,
                    isinstance(item.evidence, QueryResult),
                    _query(item.evidence) if isinstance(item.evidence, QueryResult) else _send(item.evidence),
                ]
                for item in value.late_evidence
            ],
            [
                [_security(item.security), item.reason, _plan(item.plan) if item.plan else None]
                for item in value.sell_items
            ],
            value.created_at.isoformat() if value.created_at else None,
            value.updated_at.isoformat() if value.updated_at else None,
            value.error_code,
            value.running,
            _query(
                QueryResult(
                    value.account_snapshot.account_id,
                    value.account_snapshot.trading_date,
                    False,
                    (),
                    (),
                    account=value.account_snapshot,
                )
            )
            if value.account_snapshot
            else None,
        ],
        ensure_ascii=False,
    )


def load_task(payload: str) -> TaskProgress:
    """
    返回纯合同值，不向核心泄漏 ORM 或 JSON 数据。
    """
    value = json.loads(payload)
    if not isinstance(value, list) or len(value) != 20 or not isinstance(value[0], list) or len(value[0]) not in (7, 8):
        raise ValueError("任务记录不是完整 DB10 格式。")
    send = value[8]
    return TaskProgress(
        OperationRequest(
            value[0][0],
            value[0][1],
            OperationAction(value[0][2]),
            OperationTrigger(value[0][3]),
            _read_security(value[0][4]) if value[0][4] else None,
            value[0][5],
            value[0][6],
            value[0][7] if len(value[0]) == 8 else None,
        ),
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
        tuple(
            BuyItem(
                _read_security(item[0]),
                item[1],
                _read_buy_plan(item[2]) if item[2] else None,
                _read_opening(item[3]) if item[3] else None,
            )
            for item in value[10]
        ),
        tuple(
            OrderProgress(
                item[0],
                _read_plan(item[1]),
                TaskStatus(item[2]),
                datetime.fromisoformat(item[3]) if item[3] else None,
                _read_send(item[4]) if item[4] else None,
                item[5],
                OrderState(item[6]),
                Side(item[7]),
                _read_order(item[8]) if item[8] else None,
                tuple(_read_cancel(action) for action in item[9]),
                Board(item[10]) if item[10] else None,
                _read_reference(item[11]) if item[11] else None,
            )
            for item in value[11]
        ),
        tuple(
            QueryObservation(
                _read_query_request(item[0]),
                datetime.fromisoformat(item[1]),
                _read_query(item[2]) if item[2] else None,
                item[3],
            )
            for item in value[12]
        ),
        tuple(
            LateEvidence(item[0], item[1], _read_query(item[3]) if item[2] else _read_send(item[3]))
            for item in value[13]
        ),
        tuple(
            SellItem(_read_security(item[0]), item[1], _read_sell_item_plan(item[2]) if item[2] else None)
            for item in value[14]
        ),
        datetime.fromisoformat(value[15]) if value[15] else None,
        datetime.fromisoformat(value[16]) if value[16] else None,
        value[17],
        value[18],
        _read_query(value[19]).account if value[19] else None,
    )


def _read_sell_item_plan(value: Any) -> SellPlan:
    plan = _read_plan(value)
    if not isinstance(plan, SellPlan):
        raise TypeError("卖出计划格式无效。")
    return plan


def _send(value: SendEvidence) -> list[object]:
    return [value.status.value, _reference(value.reference) if value.reference else None, value.reason]


def _read_send(value: Any) -> SendEvidence:
    return SendEvidence(SendStatus(value[0]), _read_reference(value[1]) if value[1] else None, value[2])


def dump_ledger(value: Ledger) -> str:
    """
    现金、份额、买卖预占、逐笔去重、lot 锁存与暂停共用当前 DB8 账本记录。
    """
    return json.dumps(
        [
            str(value.cash),
            [
                [item.pool_id, _security(item.security), item.quantity, str(item.cost), str(item.principal)]
                for item in value.holdings
            ],
            [
                [
                    item.order_id,
                    item.plan_id,
                    item.pool_id,
                    _security(item.security),
                    str(item.amount),
                    item.remaining_quantity,
                    str(item.principal),
                    str(item.fee),
                ]
                for item in value.reservations
            ],
            [_fill(item) for item in value.fills],
            [
                [
                    item.lot_id,
                    item.order_id,
                    item.pool_id,
                    _security(item.security),
                    item.fill_id,
                    item.filled_on.isoformat(),
                    item.quantity,
                    str(item.principal),
                    str(item.cost),
                    item.duration_due,
                    item.timed_due,
                ]
                for item in value.lots
            ],
            [
                [
                    _security(item.security) if item.security else None,
                    item.pool_id,
                    item.reason,
                    item.created_at.isoformat(),
                    item.sell_only,
                    item.order_id,
                ]
                for item in value.pauses
            ],
            [[_security(item.security), sell_reservation_record(item)] for item in value.sell_reservations],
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
        tuple(
            Holding(item[0], _read_security(item[1]), item[2], Decimal(item[3]), Decimal(item[4])) for item in value[1]
        ),
        tuple(
            Reservation(
                item[0],
                item[1],
                item[2],
                _read_security(item[3]),
                Decimal(item[4]),
                item[5],
                Decimal(item[6]),
                Decimal(item[7]),
            )
            for item in value[2]
        ),
        tuple(_read_fill(item) for item in value[3]),
        tuple(
            HoldingLot(
                item[0],
                item[1],
                item[2],
                _read_security(item[3]),
                item[4],
                date.fromisoformat(item[5]),
                item[6],
                Decimal(item[7]),
                Decimal(item[8]),
                item[9],
                item[10],
            )
            for item in value[4]
        ),
        tuple(
            TradingPause(
                _read_security(item[0]) if item[0] else None,
                item[1],
                item[2],
                datetime.fromisoformat(item[3]),
                item[4],
                item[5],
            )
            for item in value[5]
        ),
        tuple(read_sell_reservation(item[1], _read_security(item[0])) for item in value[6]),
    )
