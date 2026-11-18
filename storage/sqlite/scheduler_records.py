"""
DB11 独立调度记录的显式映射，保留原任务与坏成交证据的既有格式。
"""

import json
import re
from datetime import date, datetime

from contracts.core import OperationAction, OperationRequest, OperationTrigger
from contracts.management import AutomationChange, AutomationSettings, CommandResult, TimeRecoveryRequest
from contracts.scheduler import ScheduledTrigger, SchedulerAudit, SchedulerState, TimePause


def dump_scheduler(state: SchedulerState) -> str:
    """
    保存设置、时间范围、原轮次及审计，不序列化后台对象或未来任务队列。
    """
    return json.dumps(
        {
            "settings": [state.settings.sell_interval_seconds, state.settings.order_tracking],
            "epoch": state.epoch,
            "pauses": [[item.scope, item.at.isoformat(), item.reason] for item in state.pauses],
            "admissions": [
                [
                    item.request.request_id,
                    item.request.pool_id,
                    item.request.action.value,
                    item.scheduled_at.isoformat(),
                    item.configuration_version,
                    item.generation,
                    item.epoch,
                    *([{"combination_id": item.request.combination_id}] if item.request.combination_id else []),
                ]
                for item in state.admissions
            ],
            "audits": [
                [
                    "automation" if isinstance(item.request, AutomationChange) else "time",
                    [
                        item.request.request_id,
                        item.request.side,
                        item.request.enabled,
                        item.request.preview_token,
                        list(item.request.confirmed_pool_ids),
                        *(
                            [{"pool_id": item.request.pool_id, "combination_id": item.request.combination_id}]
                            if item.request.pool_id is not None
                            else []
                        ),
                    ]
                    if isinstance(item.request, AutomationChange)
                    else [
                        item.request.request_id,
                        item.request.scope,
                        item.request.confirmed_date.isoformat(),
                        item.request.confirmed_phase,
                        item.request.source,
                    ],
                    item.result.status,
                    item.result.message,
                    item.at.isoformat(),
                ]
                for item in state.audits
            ],
        },
        ensure_ascii=False,
    )


def _combination_id(item: list) -> str | None:
    if len(item) == 7:
        return None
    if (
        len(item) == 8
        and item[2] == OperationAction.POOL_POLL
        and isinstance(extension := item[7], dict)
        and set(extension) == {"combination_id"}
        and isinstance(value := extension["combination_id"], str)
        and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", value)
    ):
        return value
    raise ValueError("调度原轮次的组合身份无效。")


def load_scheduler(payload: str) -> SchedulerState:
    """
    精确校验当前新格式，未知结构拒绝打开而不改写现场。
    """
    value = json.loads(payload)
    if not isinstance(value, dict) or set(value) != {"settings", "epoch", "pauses", "admissions", "audits"}:
        raise ValueError("调度记录不是完整 DB11 格式。")
    settings = value["settings"]
    if (
        len(settings) != 2
        or type(settings[0]) is not int
        or not 1 <= settings[0] <= 86400
        or type(settings[1]) is not bool
        or type(value["epoch"]) is not int
        or value["epoch"] < 0
    ):
        raise ValueError("调度设置或时间代次无效。")
    pauses = tuple(TimePause(item[0], datetime.fromisoformat(item[1]), item[2]) for item in value["pauses"])
    if any(item.scope not in ("clock", "calendar") or item.at.utcoffset() is None for item in pauses):
        raise ValueError("时间暂停范围或时间无效。")
    if len({item.scope for item in pauses}) != len(pauses):
        raise ValueError("时间暂停范围重复。")
    admissions = tuple(
        ScheduledTrigger(
            OperationRequest(
                item[0],
                item[1],
                OperationAction(item[2]),
                OperationTrigger.AUTOMATIC,
                combination_id=_combination_id(item),
            ),
            datetime.fromisoformat(item[3]),
            item[4],
            item[5],
            item[6],
        )
        for item in value["admissions"]
    )
    if any(
        not item.request.request_id
        or item.request.action not in (OperationAction.POOL_POLL, OperationAction.SELL, OperationAction.ORDER_QUERY)
        or item.scheduled_at.utcoffset() is None
        or any(
            type(number) is not int or number < 0
            for number in (item.configuration_version, item.generation, item.epoch)
        )
        for item in admissions
    ):
        raise ValueError("调度原轮次身份、动作、时间或代次无效。")
    audits = []
    for item in value["audits"]:
        request = item[1]
        if item[0] == "automation":
            target = {}
            if len(request) != 5 and (
                len(request) != 6
                or not isinstance(target := request[5], dict)
                or set(target) != {"pool_id", "combination_id"}
                or not isinstance(target["pool_id"], str)
                or not target["pool_id"]
                or target["combination_id"] is not None
                and (
                    request[1] != "buy"
                    or not isinstance(target["combination_id"], str)
                    or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", target["combination_id"])
                )
            ):
                raise ValueError("授权审计范围无效。")
            command = AutomationChange(request[0], request[1], request[2], request[3], tuple(request[4]), **target)
            if command.side not in ("buy", "sell") or type(command.enabled) is not bool:
                raise ValueError("授权审计方向或开关无效。")
        elif item[0] == "time":
            command = TimeRecoveryRequest(
                request[0], request[1], date.fromisoformat(request[2]), request[3], request[4]
            )
        else:
            raise ValueError("未知调度审计类型。")
        audits.append(SchedulerAudit(command, CommandResult(item[2], item[3]), datetime.fromisoformat(item[4])))
        if not command.request_id or item[2] not in ("passed", "failed") or audits[-1].at.utcoffset() is None:
            raise ValueError("调度审计身份、结果或时间无效。")
    if len({item.request.request_id for item in audits}) != len(audits) or len(
        {item.request.request_id for item in admissions}
    ) != len(admissions):
        raise ValueError("调度请求身份重复。")
    return SchedulerState(AutomationSettings(*settings), pauses, value["epoch"], admissions, tuple(audits))
