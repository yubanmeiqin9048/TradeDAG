"""
公式当前定义的 SQLite 仓储；沿用新工作台单库与显式短事务。
"""

import sqlite3
from uuid import UUID

from contracts.formulas import Formula, FormulaPreset
from storage.workbench import WorkbenchStore


def initialize_formulas(store: WorkbenchStore) -> None:
    """
    在已识别的新格式库中幂等建立公式表，不占用独立的全局 schema 版本。
    """
    with store.transaction() as unit:
        unit.connection.execute(
            "CREATE TABLE IF NOT EXISTS formulas (formula_id TEXT PRIMARY KEY, payload TEXT NOT NULL)"
        )
        unit.connection.execute(
            "CREATE TABLE IF NOT EXISTS formula_presets (formula_id TEXT NOT NULL REFERENCES formulas(formula_id), name TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY (formula_id, name))"
        )
        unit.commit()


class FormulaRepository:
    """
    只在调用方持有的工作单元内操作公式，绝不自行提交。
    """

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection

    def get(self, formula_id: UUID) -> Formula | None:
        """
        按稳定身份读当前定义，归档仍可读取。
        """
        row = self.connection.execute(
            "SELECT payload FROM formulas WHERE formula_id = ?", (str(formula_id),)
        ).fetchone()
        return Formula.model_validate_json(row[0]) if row else None

    def save(self, formula: Formula) -> None:
        """
        原子替换单份当前定义，不积累公式版本。
        """
        self.connection.execute(
            "INSERT INTO formulas VALUES (?, ?) ON CONFLICT(formula_id) DO UPDATE SET payload=excluded.payload",
            (str(formula.formula_id), formula.model_dump_json()),
        )

    def list_formulas(self, offset: int, limit: int, archived: bool) -> tuple[list[Formula], int]:
        """
        按稳定身份及归档状态分页。
        """
        condition = "json_extract(payload, '$.archived') = ?"
        rows = self.connection.execute(
            f"SELECT payload FROM formulas WHERE {condition} ORDER BY formula_id LIMIT ? OFFSET ?",
            (archived, limit, offset),
        )
        total = self.connection.execute(f"SELECT count(*) FROM formulas WHERE {condition}", (archived,)).fetchone()[0]
        return [Formula.model_validate_json(row[0]) for row in rows], total

    def save_preset(self, formula_id: UUID, preset: FormulaPreset) -> None:
        """
        同公式同名预设替换完整参数，不更新任何工作流。
        """
        self.connection.execute(
            "INSERT INTO formula_presets VALUES (?, ?, ?) ON CONFLICT(formula_id, name) DO UPDATE SET payload=excluded.payload",
            (str(formula_id), preset.name, preset.model_dump_json()),
        )

    def presets(self, formula_id: UUID) -> list[FormulaPreset]:
        """
        按名称读取独立参数值对象。
        """
        rows = self.connection.execute(
            "SELECT payload FROM formula_presets WHERE formula_id = ? ORDER BY name", (str(formula_id),)
        )
        return [FormulaPreset.model_validate_json(row[0]) for row in rows]
