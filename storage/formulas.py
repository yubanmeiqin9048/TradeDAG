"""
公式定义、轮次快照与参数预设的集中存储定义及类型化查询接口。
"""

from __future__ import annotations

from sqlite3 import Connection

from pydantic import TypeAdapter

from contracts.formulas import Definition, FormulaSnapshot
from contracts.runtime import ReadTx, WriteTx
from contracts.workbench import Preset

from .change_tracking import ChangeRule
from .schema import SchemaComponent
from .tx import _read_conn, _write_conn

_DEFINITION = TypeAdapter(Definition)
_SNAPSHOT = TypeAdapter(FormulaSnapshot)


def _install_formulas_tables(conn: Connection) -> None:
    """
    在初始化事务内创建公式定义、轮次快照和参数预设表，并写入内置公式。

    :param conn: 初始化事务内的底层 SQLite 连接。
    """
    from factors.builtin_formulas import BUILTIN_FORMULAS

    conn.execute("CREATE TABLE formula_definition(id TEXT PRIMARY KEY, body BLOB NOT NULL)")
    conn.execute("CREATE TABLE formula_snapshot(id TEXT PRIMARY KEY, run_id TEXT NOT NULL, body BLOB NOT NULL)")
    conn.execute(
        "CREATE TABLE formula_preset("
        "formula_id TEXT REFERENCES formula_definition(id), id TEXT, body BLOB NOT NULL, PRIMARY KEY(formula_id,id))"
    )
    conn.executemany(
        "INSERT INTO formula_definition VALUES(?,?)",
        ((definition.formula_id, _DEFINITION.dump_json(definition)) for definition in BUILTIN_FORMULAS),
    )


FORMULAS_SCHEMA = SchemaComponent(
    name="formulas",
    tables=("formula_definition", "formula_snapshot", "formula_preset"),
    indexes=(),
    install=_install_formulas_tables,
    change_rules=(
        ChangeRule("formula_definition", ("body",), ("formulas",)),
        ChangeRule("formula_preset", ("body",), ("formulas",)),
    ),
)


class FormulaStore:
    """
    公式业务的类型化存储访问接口；仅接收受限事务句柄，不暴露表名、SQL 或底层连接。
    """

    def list_definitions(self, tx: ReadTx) -> tuple[Definition, ...]:
        """
        按稳定公式标识升序返回当前公式库中的全部公式定义（含归档公式）。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :return: 按 formula_id 排序的公式定义元组。
        """
        conn = _read_conn(tx)
        return tuple(
            _DEFINITION.validate_json(row[0]) for row in conn.execute("SELECT body FROM formula_definition ORDER BY id")
        )

    def get_definition(self, tx: ReadTx, formula_id: str) -> Definition | None:
        """
        按稳定公式标识读取当前公式定义（含归档公式）。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param formula_id: 公式稳定标识。
        :return: 找到时返回当前公式定义，不存在时返回 None。
        """
        row = _read_conn(tx).execute("SELECT body FROM formula_definition WHERE id=?", (formula_id,)).fetchone()
        return _DEFINITION.validate_json(row[0]) if row is not None else None

    def save_definition(self, tx: WriteTx, definition: Definition) -> None:
        """
        保存或更新当前公式定义；内容未变化时覆盖为原值，不触发虚假变更通知。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param definition: 已校验的公式定义。
        """
        _write_conn(tx).execute(
            "INSERT INTO formula_definition VALUES(?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
            (definition.formula_id, _DEFINITION.dump_json(definition)),
        )

    def save_snapshot(self, tx: WriteTx, snapshot: FormulaSnapshot) -> None:
        """
        写入不可变的轮次公式快照，固定轮次启动时的公式定义与实际引用口径。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param snapshot: 待持久化的轮次公式快照。
        """
        _write_conn(tx).execute(
            "INSERT INTO formula_snapshot VALUES(?,?,?)",
            (snapshot.snapshot_id, snapshot.run_id, _SNAPSHOT.dump_json(snapshot)),
        )

    def get_snapshot(self, tx: ReadTx, snapshot_id: str) -> FormulaSnapshot | None:
        """
        按快照标识读取历史轮次公式快照，不按当前公式定义重建。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param snapshot_id: 轮次公式快照标识。
        :return: 找到时返回轮次公式快照，不存在时返回 None。
        """
        row = _read_conn(tx).execute("SELECT body FROM formula_snapshot WHERE id=?", (snapshot_id,)).fetchone()
        return _SNAPSHOT.validate_json(row[0]) if row is not None else None

    def list_presets(self, tx: ReadTx, formula_id: str) -> tuple[Preset, ...]:
        """
        按预设标识升序返回指定公式下的全部命名参数预设。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param formula_id: 所属公式稳定标识。
        :return: 按 preset_id 排序的参数预设元组。
        """
        conn = _read_conn(tx)
        return tuple(
            Preset.model_validate_json(row[0])
            for row in conn.execute("SELECT body FROM formula_preset WHERE formula_id=? ORDER BY id", (formula_id,))
        )

    def save_preset(self, tx: WriteTx, preset: Preset) -> None:
        """
        保存或更新指定公式的命名参数预设；仅影响预设本身，不回写既有工作流节点。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param preset: 已校验的参数预设。
        """
        _write_conn(tx).execute(
            "INSERT INTO formula_preset VALUES(?,?,?) ON CONFLICT(formula_id,id) DO UPDATE SET body=excluded.body",
            (preset.formula_id, preset.preset_id, preset.model_dump_json().encode("utf-8")),
        )

    def delete_preset(self, tx: WriteTx, formula_id: str, preset_id: str) -> Preset | None:
        """
        删除指定公式下的命名参数预设并返回删除前的预设内容。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param formula_id: 所属公式稳定标识。
        :param preset_id: 待删除预设的稳定标识。
        :return: 删除成功时返回原预设，目标不存在时返回 None。
        """
        row = (
            _write_conn(tx)
            .execute(
                "DELETE FROM formula_preset WHERE formula_id=? AND id=? RETURNING body",
                (formula_id, preset_id),
            )
            .fetchone()
        )
        return Preset.model_validate_json(row[0]) if row is not None else None
