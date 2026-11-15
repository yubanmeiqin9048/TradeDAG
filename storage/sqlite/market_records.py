"""
独立行情缓存的固定映射，复用存储内部已有的字段、覆盖与证据序列化。
"""

import json
from datetime import date

from contracts.market import (
    CalendarRequest,
    CalendarResult,
    DailyBar,
    DailyField,
    HistoryRequest,
    HistoryResult,
    ResultStatus,
)
from storage.sqlite.records import (
    _calendar,
    _daily_bar,
    _issue,
    _read_calendar,
    _read_daily_bar,
    _read_issue,
    _read_security,
    _security,
)


def calendar_key(request: CalendarRequest) -> str:
    """
    共用日历仍区分消费交易所与闭区间需求，不用首尾猜测实际覆盖。
    """
    return json.dumps([request.exchange.value, request.start.isoformat(), request.end.isoformat()], ensure_ascii=False)


def dump_calendar(result: CalendarResult) -> str:
    """
    原样保存日历口径、日期覆盖、失败及原始证据。
    """
    return json.dumps(_calendar(result), ensure_ascii=False)


def load_calendar(payload: str) -> CalendarResult:
    """
    返回冻结合同值，不暴露内部 JSON。
    """
    return _read_calendar(json.loads(payload))


def history_key(request: HistoryRequest, cutoff: date) -> str:
    """
    不复权口径与全部请求字段参与键；实际覆盖保存在结果中，不推定补齐。
    """
    return json.dumps(
        [
            _security(request.security),
            "unadjusted",
            request.as_of.isoformat(),
            request.window,
            request.calendar_start.isoformat(),
            [field.value for field in request.fields],
            request.end.isoformat() if request.end else None,
            cutoff.isoformat(),
        ],
        ensure_ascii=False,
    )


def dump_history(result: HistoryResult) -> str:
    """
    复用逐字段十进制、原时刻与版本映射保存窗口、需求及覆盖。
    """
    request = result.request
    return json.dumps(
        {
            "request": [
                _security(request.security),
                request.as_of.isoformat(),
                request.window,
                request.calendar_start.isoformat(),
                [field.value for field in request.fields],
                request.end.isoformat() if request.end else None,
            ],
            "cutoff": result.cutoff.isoformat(),
            "expected_dates": [day.isoformat() for day in result.expected_dates],
            "bars": [_daily_bar(bar) for bar in result.bars],
            "calendar": _calendar(result.calendar),
            "status": result.status.value,
            "issues": [_issue(issue) for issue in result.issues],
        },
        ensure_ascii=False,
    )


def load_history(payload: str) -> HistoryResult:
    """
    重建纯冻结合同值，不发布伪造的新获取版本。
    """
    value = json.loads(payload)
    request = value["request"]
    return HistoryResult(
        HistoryRequest(
            _read_security(request[0]),
            date.fromisoformat(request[1]),
            request[2],
            date.fromisoformat(request[3]),
            tuple(DailyField(field) for field in request[4]),
            date.fromisoformat(request[5]) if request[5] else None,
        ),
        date.fromisoformat(value["cutoff"]),
        tuple(date.fromisoformat(day) for day in value["expected_dates"]),
        tuple(_read_daily_bar(bar) for bar in value["bars"]),
        _read_calendar(value["calendar"]),
        ResultStatus(value["status"]),
        tuple(_read_issue(issue) for issue in value["issues"]),
    )


def history_conflict_key(bar: DailyBar) -> str:
    """
    字段冲突按证券、日期和不复权口径共享，不局限某次窗口需求。
    """
    return json.dumps([_security(bar.security), bar.trading_date.isoformat(), "unadjusted"], ensure_ascii=False)


def validate_market_cache(kind: str, key: str, payload: str) -> None:
    """
    普通打开只校验当前固定记录及键，不修复、补表或迁移旧格式。
    """
    if kind in ("calendar", "calendar_day"):
        calendar = load_calendar(payload)
        expected = calendar_key(calendar.request) if kind == "calendar" else calendar.request.start.isoformat()
        if key != expected or (
            kind == "calendar_day"
            and (
                len(calendar.days) != 1
                or calendar.request.start != calendar.request.end
                or calendar.days[0].trading_date != calendar.request.start
            )
        ):
            raise ValueError("日历缓存身份不匹配")
    elif kind == "history":
        history = load_history(payload)
        if key != history_key(history.request, history.cutoff):
            raise ValueError("历史缓存身份不匹配")
    elif kind == "history_conflict":
        bar = _read_daily_bar(json.loads(payload))
        if (
            key != history_conflict_key(bar)
            or not bar.fields
            or any(
                item.value is not None or not item.observations or item.reason != "字段来源冲突" for item in bar.fields
            )
        ):
            raise ValueError("历史冲突缓存身份不匹配")
    else:
        raise ValueError("行情缓存类别未知")
