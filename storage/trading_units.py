"""
交易单元独立仓储；复用工作台同一个 SQLite 短事务，不自行提交。
"""

import sqlite3
from uuid import UUID

from contracts.trading_units import AssignmentPreview, CreateUnit, FeeRule, PositionLot, TradingUnit, UnitReservation


class TradingUnitRepository:
    """
    仅在 WorkbenchStore.transaction 内使用，提交由工作单元统一负责。
    """

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection

    def initialize(self) -> None:
        """
        为新格式基线增补本职责表，不修改全局 schema 版本。
        """
        self.connection.execute(
            "CREATE TABLE IF NOT EXISTS trading_units (unit_id TEXT PRIMARY KEY, payload TEXT NOT NULL)"
        )
        self.connection.execute(
            "CREATE TABLE IF NOT EXISTS unit_creation (request_id TEXT PRIMARY KEY, command TEXT NOT NULL, result TEXT NOT NULL)"
        )
        self.connection.execute(
            "CREATE TABLE IF NOT EXISTS ledger_state (singleton INTEGER PRIMARY KEY CHECK(singleton=1), revision INTEGER NOT NULL, account_id TEXT)"
        )
        self.connection.execute("INSERT OR IGNORE INTO ledger_state VALUES (1,0,NULL)")
        self.connection.execute(
            "CREATE TABLE IF NOT EXISTS position_lots (lot_id TEXT PRIMARY KEY, unit_id TEXT NOT NULL REFERENCES trading_units(unit_id), payload TEXT NOT NULL)"
        )
        self.connection.execute(
            "CREATE TABLE IF NOT EXISTS asset_assignments (preview_id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, payload TEXT NOT NULL)"
        )
        self.connection.execute(
            "CREATE TABLE IF NOT EXISTS unit_reservations (order_id TEXT PRIMARY KEY, unit_id TEXT NOT NULL REFERENCES trading_units(unit_id), payload TEXT NOT NULL)"
        )
        self.connection.execute(
            "CREATE TABLE IF NOT EXISTS unit_references (workflow_id TEXT NOT NULL, unit_id TEXT NOT NULL REFERENCES trading_units(unit_id), PRIMARY KEY(workflow_id,unit_id))"
        )
        self.connection.execute(
            "CREATE TABLE IF NOT EXISTS unit_fee_rules (rule_id TEXT PRIMARY KEY, revision INTEGER NOT NULL UNIQUE, payload TEXT NOT NULL)"
        )

    def get(self, unit_id: UUID) -> TradingUnit | None:
        """
        返回最新单元；不存在为 None。
        """
        row = self.connection.execute("SELECT payload FROM trading_units WHERE unit_id=?", (str(unit_id),)).fetchone()
        return TradingUnit.model_validate_json(row[0]) if row else None

    def list_units(self) -> list[TradingUnit]:
        """
        返回全部单元，资产核对不按展示分页截断。
        """
        return [
            TradingUnit.model_validate_json(row[0])
            for row in self.connection.execute("SELECT payload FROM trading_units ORDER BY unit_id")
        ]

    def save(self, unit: TradingUnit) -> None:
        """
        保存最新配置和余额，调用者负责业务一致性。
        """
        self.connection.execute(
            "INSERT INTO trading_units VALUES (?,?) ON CONFLICT(unit_id) DO UPDATE SET payload=excluded.payload",
            (str(unit.unit_id), unit.model_dump_json()),
        )
        self.touch()

    def created(self, request_id: UUID) -> tuple[CreateUnit, TradingUnit] | None:
        """
        重试返回首次创建结果，不被后续改名改变。
        """
        row = self.connection.execute(
            "SELECT command,result FROM unit_creation WHERE request_id=?", (str(request_id),)
        ).fetchone()
        return (CreateUnit.model_validate_json(row[0]), TradingUnit.model_validate_json(row[1])) if row else None

    def record_creation(self, command: CreateUnit, unit: TradingUnit) -> None:
        """
        新建结果和单元在同一事务提交。
        """
        self.connection.execute(
            "INSERT INTO unit_creation VALUES (?,?,?)",
            (str(command.request_id), command.model_dump_json(), unit.model_dump_json()),
        )

    def state(self) -> tuple[int, str | None]:
        """
        返回账本变化序号和首次确认绑定的账户身份。
        """
        row = self.connection.execute("SELECT revision,account_id FROM ledger_state WHERE singleton=1").fetchone()
        return row[0], row[1]

    def touch(self) -> None:
        """
        每次资产、配置或占用变动递增；与写入在同一事务。
        """
        self.connection.execute("UPDATE ledger_state SET revision=revision+1 WHERE singleton=1")

    def bind_account(self, account_id: str) -> None:
        """
        仅首次归属确认绑定账户；后续一致性由业务服务检查。
        """
        self.connection.execute("UPDATE ledger_state SET account_id=? WHERE singleton=1", (account_id,))

    def lots(self, unit_id: UUID | None = None) -> list[PositionLot]:
        """
        读取全部或单元批次，不跨单元汇总。
        """
        rows = self.connection.execute(
            "SELECT payload FROM position_lots WHERE (? IS NULL OR unit_id=?) ORDER BY lot_id",
            (str(unit_id) if unit_id else None, str(unit_id)),
        )
        return [PositionLot.model_validate_json(row[0]) for row in rows]

    def save_lot(self, lot: PositionLot) -> None:
        """
        写入真实归属批次；后续成交核算在同一工作单元更新剩余份额。
        """
        self.connection.execute(
            "INSERT INTO position_lots VALUES (?,?,?) ON CONFLICT(lot_id) DO UPDATE SET payload=excluded.payload",
            (str(lot.lot_id), str(lot.unit_id), lot.model_dump_json()),
        )
        self.touch()

    def preview(self, identity: UUID, *, by_request: bool = False) -> AssignmentPreview | None:
        """
        按稳定预览或请求身份查询确认状态。
        """
        column = "request_id" if by_request else "preview_id"
        row = self.connection.execute(
            f"SELECT payload FROM asset_assignments WHERE {column}=?", (str(identity),)
        ).fetchone()
        return AssignmentPreview.model_validate_json(row[0]) if row else None

    def save_preview(self, preview: AssignmentPreview) -> None:
        """
        固定预览及确认回执，不递增资源序号。
        """
        self.connection.execute(
            "INSERT INTO asset_assignments VALUES (?,?,?) ON CONFLICT(preview_id) DO UPDATE SET payload=excluded.payload",
            (str(preview.preview_id), str(preview.command.request_id), preview.model_dump_json()),
        )

    def reservations(self, unit_id: UUID | None = None) -> list[UnitReservation]:
        """
        读取剩余占用；仅执行核对职责可在原子事务中增改或解除。
        """
        rows = self.connection.execute(
            "SELECT payload FROM unit_reservations WHERE (? IS NULL OR unit_id=?) ORDER BY order_id",
            (str(unit_id) if unit_id else None, str(unit_id)),
        )
        return [UnitReservation.model_validate_json(row[0]) for row in rows]

    def save_reservation(self, reservation: UnitReservation) -> None:
        """
        与原单在同一工作单元保存；资源准入由规划/执行服务负责。
        """
        self.connection.execute(
            "INSERT INTO unit_reservations VALUES (?,?,?) ON CONFLICT(order_id) DO UPDATE SET payload=excluded.payload",
            (str(reservation.order_id), str(reservation.unit_id), reservation.model_dump_json()),
        )
        self.touch()

    def release_reservation(self, order_id: UUID) -> None:
        """
        仅在执行职责确认终结后删除，未知或撤单请求不得调用。
        """
        self.connection.execute("DELETE FROM unit_reservations WHERE order_id=?", (str(order_id),))
        self.touch()

    def replace_references(self, workflow_id: UUID, unit_ids: list[UUID]) -> None:
        """
        工作流保存/归档在同一事务更新有效引用，不能借此删除未决原单。
        """
        self.connection.execute("DELETE FROM unit_references WHERE workflow_id=?", (str(workflow_id),))
        self.connection.executemany(
            "INSERT INTO unit_references VALUES (?,?)",
            [(str(workflow_id), str(identity)) for identity in set(unit_ids)],
        )
        self.touch()

    def references(self, unit_id: UUID) -> list[UUID]:
        """
        返回仍有效的工作流引用身份。
        """
        return [
            UUID(row[0])
            for row in self.connection.execute(
                "SELECT workflow_id FROM unit_references WHERE unit_id=? ORDER BY workflow_id", (str(unit_id),)
            )
        ]

    def delete(self, unit_id: UUID) -> None:
        """
        业务已确认无资产、原单或引用后删除配置；请求历史仍保留。
        """
        self.connection.execute("DELETE FROM trading_units WHERE unit_id=?", (str(unit_id),))
        self.touch()

    def fee_rule(self, rule_id: UUID | None = None) -> FeeRule | None:
        """
        不传身份读取最新设置；传身份读取固定快照，后续修改不改变它。
        """
        row = self.connection.execute(
            "SELECT payload FROM unit_fee_rules WHERE (? IS NULL OR rule_id=?) ORDER BY revision DESC LIMIT 1",
            (str(rule_id) if rule_id else None, str(rule_id)),
        ).fetchone()
        return FeeRule.model_validate_json(row[0]) if row else None

    def save_fee_rule(self, rule: FeeRule) -> None:
        """
        追加不可变规则快照，费用设置不会重写旧计划引用。
        """
        self.connection.execute(
            "INSERT INTO unit_fee_rules VALUES (?,?,?)", (str(rule.rule_id), rule.revision, rule.model_dump_json())
        )
