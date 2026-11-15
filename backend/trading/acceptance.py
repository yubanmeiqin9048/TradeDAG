"""
来源、四板块和终端独立存证；离线结果永远不能替代在线或实机验收。
"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from trading.market_data import Clock, SourceError
from trading.models import AcceptanceEvidence

CHECKLISTS: dict[str, dict[str, dict[str, str]]] = {
    "source": {
        "pool": {
            "identity_date": "证券身份与本次交易日验证",
            "opening_units": "open_price 元、open_rise 百分比及有效昨收参考价",
        },
        "calendar": {"coverage_refresh": "各市场日历实际覆盖、完整性、刷新及合同局限"},
        "history": {
            "units_suspension": "不复权元/股/元单位及历史停牌占位",
            "cash_dividend": "独立现金分红及历史 preclose 样例",
            "bonus_split": "独立送转及调整序列样例",
            "rights_issue": "独立配股及调整序列样例",
            "beijing_coverage": "北交所实际历史覆盖",
        },
        "quotes": {
            "identity_time": "TDX 证券身份、源日期、源时刻及5秒有效性",
            "book_bounds": "盘口、价格档位、涨跌停边界及停牌",
            "gap_lunch": "09:25间隙及午休报价与定价依据",
            "authorization": "行情服务及数据使用授权",
        },
    },
    "market": {
        key: {
            "identity": "普通股票身份、所属市场与板块",
            "quotes": "完整行情、源时刻、价格边界及停牌",
            "rules": "现行申报数量、档位、阶段端点及规则版本",
            "terminal": "Windows 终端本板块买卖及撤单受理与可靠关联",
        }
        for key in ("main", "chinext", "star", "beijing")
    },
    "terminal": {
        "xiadan": {
            "daily_query": "资金、持仓、当日委托和当日成交四类查询",
            "query": "四类完整新鲜查询、原委托日/合同/成交关联及历史覆盖",
            "submit": "买卖发送、受理、拒绝、部分及全部成交证据",
            "cancel": "撤单受理、成交交错及余量最终确认",
            "gap_lunch": "09:25间隙及午休缓存、拒绝、延后受理和定价",
            "interruption": "发送/查询中断、重启核对及未知结果不重发",
        },
        "portable": {
            "runtime": "包含Python、依赖及构建前端的便携包实机启动",
            "paths": "中文及空格路径、数据目录权限",
            "lifecycle": "端口占用、重复启动、退出及停止发送",
            "upgrade_restore": "停机升级、迁移失败、旧备份补核及恢复",
        },
    },
}
NAMES = {
    "main": "沪深主板",
    "chinext": "创业板",
    "star": "科创板",
    "beijing": "北交所",
    "pool": "选股来源",
    "calendar": "BaoStock 日历",
    "history": "BaoStock 历史",
    "quotes": "TDX 行情",
    "xiadan": "xiadan.exe",
    "portable": "Windows 便携包",
}


class AcceptanceRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    evidence_id: str = Field(
        min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.:-]+$"
    )
    scope: Literal["source", "market", "terminal"]
    key: str
    item: str
    result: Literal["passed", "failed", "pending"]
    verification: Literal["offline", "online", "windows"]
    version: str = Field(min_length=1, max_length=200)
    reference: str = Field(min_length=1, max_length=1000)
    notes: str = Field(min_length=1, max_length=1000)


class AcceptanceService:
    def __init__(
        self,
        engine: Engine,
        clock: Clock,
        *,
        simulated_quotes: bool = False,
        simulated_terminal: bool = False,
    ) -> None:
        self.engine, self.clock = engine, clock
        self.simulated_quotes, self.simulated_terminal = (
            simulated_quotes,
            simulated_terminal,
        )

    def record(self, request: AcceptanceRecord) -> dict[str, Any]:
        if request.item not in CHECKLISTS.get(request.scope, {}).get(request.key, {}):
            raise SourceError("acceptance_item_invalid", "验收范围或检查项不存在。")
        values = request.model_dump()
        if any(
            not str(values[key]).strip() for key in ("version", "reference", "notes")
        ):
            raise SourceError(
                "acceptance_evidence_missing",
                "请记录规则或适配版本、真实证据引用和核验说明。",
            )
        with Session(self.engine) as session:
            previous = session.get(AcceptanceEvidence, request.evidence_id)
            if previous is not None:
                if any(
                    getattr(previous, key) != value for key, value in values.items()
                ):
                    raise SourceError(
                        "request_conflict", "该证据标识已有其他验收记录。"
                    )
                return {"status": "passed", "message": "原验收证据已保存。"}
            session.add(
                AcceptanceEvidence(**values, verified_at=self.clock().isoformat())
            )
            session.commit()
        return {
            "status": "passed",
            "message": "验收证据已保存；各来源、市场和终端能力仍分别校验。",
        }

    def view(self) -> dict[str, Any]:
        with Session(self.engine) as session:
            rows = list(
                session.scalars(
                    select(AcceptanceEvidence).order_by(
                        AcceptanceEvidence.verified_at, AcceptanceEvidence.evidence_id
                    )
                )
            )
            evidence = [
                {
                    column.name: getattr(row, column.name)
                    for column in AcceptanceEvidence.__table__.columns
                }
                for row in rows
            ]
        result: dict[str, Any] = {"evidence": evidence}
        for scope, groups in CHECKLISTS.items():
            entries = []
            for key, checklist in groups.items():
                items = []
                for item, label in checklist.items():
                    records = [
                        row
                        for row in evidence
                        if (row["scope"], row["key"], row["item"]) == (scope, key, item)
                    ]
                    latest = records[-1] if records else None
                    required = (
                        "windows"
                        if scope == "terminal"
                        or scope == "market"
                        and item == "terminal"
                        else "online"
                    )
                    passed = bool(
                        latest
                        and latest["result"] == "passed"
                        and latest["verification"] == required
                    )
                    items.append(
                        {
                            "item": item,
                            "label": label,
                            "state": "passed"
                            if passed
                            else "failed"
                            if latest and latest["result"] == "failed"
                            else "pending",
                            "required_verification": required,
                            "evidence": latest,
                        }
                    )
                entries.append(
                    {
                        "key": key,
                        "name": NAMES[key],
                        "available": all(item["state"] == "passed" for item in items),
                        "items": items,
                    }
                )
            result[
                {"source": "sources", "market": "markets", "terminal": "terminals"}[
                    scope
                ]
            ] = entries
        return result

    def available(self, scope: str, key: str) -> bool:
        group = {"source": "sources", "market": "markets", "terminal": "terminals"}[
            scope
        ]
        return next(row["available"] for row in self.view()[group] if row["key"] == key)

    def check_market(self, board: str) -> None:
        if not self.simulated_quotes and not self.available("market", board):
            raise SourceError(
                "market_pending",
                f"{NAMES[board]}证券、行情、规则和终端能力尚未分别验收。",
            )
        if not self.simulated_quotes and not all(
            self.available("source", key) for key in ("quotes", "calendar")
        ):
            raise SourceError("source_pending", "真实行情及日历来源尚未验收。")

    def terminal_ready(self, adapter_accepted: bool) -> bool:
        return adapter_accepted and (
            self.simulated_terminal or self.available("terminal", "xiadan")
        )
