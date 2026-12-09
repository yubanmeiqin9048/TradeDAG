"""
公式定义、轮次快照与参数预设的集中存储定义及类型化查询接口。
"""

from __future__ import annotations

from sqlite3 import Connection

from pydantic import TypeAdapter

from contracts.formulas import Definition
from contracts.runtime import ReadTx

from .change_tracking import ChangeRule
from .schema import SchemaComponent
from .tx import _read_conn

_DEFINITION = TypeAdapter(Definition)


def install_formulas_tables(conn: Connection) -> None:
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
    install=install_formulas_tables,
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
